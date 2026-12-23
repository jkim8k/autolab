"""Placement: a stage's need x the pool's policy x what a node reports now -> one binding (I5).

- policy: the node's accelerators (a cpu device only where the node lists cpu), allow_gpus (no list, no GPU).
- capability: need.kind (gpu -> an nvidia device, cpu -> the cpu device), min_vram_gb (a cpu device has none),
  min_memory_gb (host memory), the runtime's caches present with their digest, and the first variant whose match
  (arch, accelerator, cuda) fits and whose kind the node offers (venv: host runtime and, for a lock with packages,
  a provisioned venv of that lock and python; container: container runtime and the image present).

The first fit in pool order, then device order, wins. Quiet is not checked here: only right before launch, on
the node (runner.run_stage). Nothing is provisioned and there is no fallback.
The binding carries the node's size limits, so every place that checks them reads one value (CE1).
A launch target {node?, gpu?} (02-iagent-launch.md) only narrows the candidates: the targeted device passes every
check above or the stage is NoPlacement; there is no fallback to another device.

MODULE_VERSION 1.2 (1.2: an unknown VRAM, such as unified memory [N/A], is refused for a min_vram_gb need, not a crash)
  place(pool, need, variants, probe, venv_of, caches, target)  IN need {kind, min_vram_gb, min_memory_gb}, runtime
      variants, target {node?, gpu?: uuid | nvidia-smi index | "cpu0"} or None
      OUT binding {node, device, gpu_uuid, accelerator, variant, mode, runtime, image, image_id, gpu_access, venv,
      python_version, limits} | NoPlacement(reason no_placement | target_unknown | ambiguous_target |
      target_mismatch, reasons)
  target_of(pool, target)        IN target dict or None      OUT normalized {node, gpu: (kind, value)} | NoPlacement
  node_of(pool, name)            IN node name               OUT the pool node dict
"""

MODULE_VERSION = "1.2"

ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
MAX_BYTES = 8 * 1024 ** 3                         # default max_input_bytes and max_output_bytes of a node


class NoPlacement(RuntimeError):
    def __init__(self, reasons, reason="no_placement"):
        self.reason, self.reasons = reason, reasons
        super().__init__(f"{reason}: " + "; ".join(f"{r['node']}: {r['reason']}" for r in reasons))


def target_of(pool, target):
    """The normalized launch target, refused before any probe when it is malformed, unknown or ambiguous."""
    if not target:
        return None
    if not isinstance(target, dict) or set(target) - {"node", "gpu"}:
        raise NoPlacement([{"node": "-", "reason": "target has only node and gpu"}], "target_unknown")
    node, gpu = target.get("node"), target.get("gpu")
    if node is None and gpu is None:
        return None
    names = [n["name"] for n in pool["nodes"]]
    if node is not None and node not in names:
        raise NoPlacement([{"node": str(node), "reason": "not a node of the pool"}], "target_unknown")
    if gpu is None:
        return {"node": node, "gpu": None}
    if isinstance(gpu, bool) or not isinstance(gpu, (int, str)) or (isinstance(gpu, int) and gpu < 0) or \
            (isinstance(gpu, str) and not gpu.strip()):
        raise NoPlacement([{"node": str(node), "reason": f"bad gpu {gpu!r}"}], "target_unknown")
    if isinstance(gpu, int) or (gpu.isascii() and gpu.isdigit()):
        nvidia = [n["name"] for n in pool["nodes"] if "nvidia" in (n.get("accelerators") or ())]
        if node is None and len(nvidia) > 1:
            raise NoPlacement([{"node": ",".join(nvidia), "reason": "a gpu index needs --node"}], "ambiguous_target")
        return {"node": node, "gpu": ("index", str(int(gpu)))}
    return {"node": node, "gpu": ("cpu", "cpu0") if gpu == "cpu0" else ("uuid", gpu)}


def _aimed(target, device):
    kind, value = target["gpu"]
    if kind == "cpu":
        return device["accelerator"] == "cpu"
    if kind == "index":
        return device["accelerator"] == "nvidia" and str(device.get("index")) == value
    return device["uuid"] == value


def node_of(pool, name):
    for node in pool["nodes"]:
        if node["name"] == name:
            return node
    raise KeyError(f"no node {name} in the pool")


def _cuda_ok(rule, seen):
    if not rule:
        return True
    if not seen:
        return False
    op, number = (rule[:2], rule[2:]) if rule[:2] in (">=", "==") else ("==", rule)
    have, want = tuple(int(x) for x in seen.split(".")), tuple(int(x) for x in number.split("."))
    return have >= want if op == ">=" else have[:len(want)] == want


def _variant(variants, arch, accelerator, seen, node, venv_of):
    reasons, runtimes = [], node.get("runtimes") or ["host"]
    present = {ref for ref, info in (seen.get("images") or {}).items() if info is not None}
    for index, variant in enumerate(variants):
        match, venv = variant["match"], venv_of(variant)
        if match.get("arch") and match["arch"] != arch:
            reasons.append(f"variant {index}: arch {match['arch']} != {arch}")
        elif match.get("accelerator", accelerator) != accelerator and not (
                match.get("accelerator") == "none" and accelerator == "cpu"):
            reasons.append(f"variant {index}: accelerator {match['accelerator']} != {accelerator}")
        elif not _cuda_ok(match.get("cuda"), seen.get("cuda") if accelerator == "nvidia" else None):
            reasons.append(f"variant {index}: cuda {match['cuda']} not met by {seen.get('cuda')}")
        elif variant["kind"] == "container" and ("container" not in runtimes or variant["image"] not in present):
            reasons.append(f"variant {index}: no container runtime or the image is not on the node")
        elif variant["kind"] == "venv" and "host" not in runtimes:
            reasons.append(f"variant {index}: the node offers no host runtime")
        elif venv and not node.get("cache_root"):
            reasons.append(f"variant {index}: no_cache_root (a provisioned venv lives under cache_root)")
        elif venv and not any(v.get("lock_sha256") == venv and v.get("python_version") == variant.get(
                "python", v.get("python_version")) for v in seen.get("venvs") or []):
            reasons.append(f"variant {index}: venv_not_provisioned (lock {venv[:12]})")
        else:
            return index, None
    return None, "; ".join(reasons) or "the runtime has no variant"


def place(pool, need, variants, probe, *, venv_of, caches=(), target=None):
    """One binding for a stage, or NoPlacement with every node's reason. probe(node, images) is read-only."""
    reasons, target, kind = [], target_of(pool, target), need.get("kind")
    if target and target["gpu"] and (kind == "cpu" and target["gpu"][0] != "cpu" or
                                     kind == "gpu" and target["gpu"][0] == "cpu"):
        raise NoPlacement([{"node": str(target["node"]), "reason": f"a {kind} stage cannot run on {target['gpu'][1]}"}],
                          "target_mismatch")
    aimed_seen = scanned = False
    for node in pool["nodes"]:
        name, accelerators = node["name"], node.get("accelerators") or ["cpu"]
        if target and target["node"] and name != target["node"]:
            continue
        if kind == "gpu" and "nvidia" not in accelerators:
            reasons.append({"node": name, "reason": "the node offers no nvidia accelerator"})
            continue
        if kind == "cpu" and "cpu" not in accelerators:
            reasons.append({"node": name, "reason": "the pool does not allow the cpu device of this node"})
            continue
        if caches and not node.get("cache_root"):
            reasons.append({"node": name, "reason": "no_cache_root (the runtime has caches)"})
            continue
        images = sorted({v["image"] for v in variants if v["kind"] == "container"})
        try:
            seen = probe(node, images)
        except (RuntimeError, ValueError, OSError) as error:
            reasons.append({"node": name, "reason": f"probe failed: {error}"})
            continue
        arch = ARCH.get(seen["host"].get("machine"), seen["host"].get("machine"))
        host_gb = (seen["host"].get("memory_mib") or 0) / 1024
        if need.get("min_memory_gb", 0) > host_gb:
            reasons.append({"node": name, "reason": f"{host_gb:.1f} GB host memory < {need['min_memory_gb']} GB"})
            continue
        present = {(c["name"], c["digest"]) for c in seen.get("caches") or []}
        missing = sorted(c["name"] for c in caches if (c["name"], c["digest"]) not in present)
        if missing:
            reasons.append({"node": name, "reason": "cache_missing: " + ", ".join(missing)})
            continue
        wanted, scanned = {"gpu": {"nvidia"}, "cpu": {"cpu"}}.get(kind, {"nvidia", "cpu"}), True
        for device in seen["devices"]:
            accelerator, where = device["accelerator"], f"{name}/{device['uuid']}"
            if accelerator not in wanted or accelerator not in accelerators:
                continue
            if target and target["gpu"]:
                if not _aimed(target, device):
                    continue
                aimed_seen = True
            mib = str(device.get("memory_mib") or "")
            memory_gb = int(mib) / 1024 if mib.isascii() and mib.isdigit() else None  # None: unknown (unified memory)
            if accelerator == "nvidia" and device["uuid"] not in (node.get("allow_gpus") or ()):
                reasons.append({"node": name, "device": where, "reason": "GPU not in allow_gpus"})
            elif accelerator == "nvidia" and need.get("min_vram_gb", 0) > 0 and (memory_gb or 0) < need["min_vram_gb"]:
                shown = "unknown" if memory_gb is None else f"{memory_gb:.1f} GB"
                reasons.append({"node": name, "device": where, "reason": f"{shown} VRAM < {need['min_vram_gb']} GB"})
            elif accelerator == "cpu" and need.get("min_vram_gb", 0) > 0:
                reasons.append({"node": name, "device": where, "reason": "a cpu device has no VRAM"})
            else:
                index, why = _variant(variants, arch, accelerator, seen, node, venv_of)
                if index is None:
                    reasons.append({"node": name, "device": where, "reason": why})
                    continue
                variant = variants[index]
                container = variant["kind"] == "container"
                return {"node": name, "device": device["uuid"], "accelerator": accelerator,
                        "gpu_uuid": device["uuid"] if accelerator == "nvidia" else None, "variant": index,
                        "mode": "test-double" if node.get("test_double") else "real",
                        "runtime": "container" if container else "host", "image": variant.get("image"),
                        "image_id": (seen["images"].get(variant["image"]) or {}).get("image_id") if container else None,
                        "gpu_access": (variant.get("gpu_access") or ("none" if accelerator == "cpu" else "cdi"))
                        if container else None,
                        "venv": venv_of(variant), "python_version": variant.get("python"),
                        "limits": {"max_input_bytes": node.get("max_input_bytes", MAX_BYTES),
                                   "max_output_bytes": node.get("max_output_bytes", MAX_BYTES)}}
        if not any(r["node"] == name for r in reasons):
            reasons.append({"node": name, "reason": f"no {kind or 'usable'} device reported"
                            + (f" for target {target['gpu'][1]}" if target and target["gpu"] else "")})
    if target and target["gpu"] and scanned and not aimed_seen:
        raise NoPlacement(reasons, "target_unknown")
    raise NoPlacement(reasons)
