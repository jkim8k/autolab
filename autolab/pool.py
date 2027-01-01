"""Placement: stage need x pool policy x node probe -> one binding or NoPlacement (I5, no fallback).

MODULE_VERSION 1.3 (1.2: unknown VRAM refused for min_vram_gb; 1.3: enforce requires.bridges vs allow_bridges)
"""

MODULE_VERSION = "1.3"
ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
MAX_BYTES = 8 * 1024**3


class NoPlacement(RuntimeError):
    def __init__(self, reasons, reason="no_placement"):
        self.reason = reason
        self.reasons = reasons
        detail = "; ".join(f"{r['node']}: {r['reason']}" for r in reasons)
        super().__init__(f"{reason}: {detail}")


def target_of(pool, target):
    if not target:
        return None
    if not isinstance(target, dict) or set(target) - {"node", "gpu"}:
        raise NoPlacement([{"node": "-", "reason": "target has only node and gpu"}], "target_unknown")
    node = target.get("node")
    gpu = target.get("gpu")
    if node is None and gpu is None:
        return None
    if node is not None and node not in [entry["name"] for entry in pool["nodes"]]:
        raise NoPlacement([{"node": str(node), "reason": "not a node of the pool"}], "target_unknown")
    if gpu is None:
        return {"node": node, "gpu": None}
    bad_gpu = (
        isinstance(gpu, bool)
        or not isinstance(gpu, (int, str))
        or (isinstance(gpu, int) and gpu < 0)
        or (isinstance(gpu, str) and not gpu.strip())
    )
    if bad_gpu:
        raise NoPlacement([{"node": str(node), "reason": f"bad gpu {gpu!r}"}], "target_unknown")
    if isinstance(gpu, int) or (gpu.isascii() and gpu.isdigit()):
        nvidia = [entry["name"] for entry in pool["nodes"] if "nvidia" in (entry.get("accelerators") or ())]
        if node is None and len(nvidia) > 1:
            raise NoPlacement(
                [{"node": ",".join(nvidia), "reason": "a gpu index needs --node"}],
                "ambiguous_target",
            )
        return {"node": node, "gpu": ("index", str(int(gpu)))}
    if gpu == "cpu0":
        return {"node": node, "gpu": ("cpu", "cpu0")}
    return {"node": node, "gpu": ("uuid", gpu)}


def _aimed(target, dev):
    kind, val = target["gpu"]
    if kind == "cpu":
        return dev["accelerator"] == "cpu"
    if kind == "index":
        return dev["accelerator"] == "nvidia" and str(dev.get("index")) == val
    return dev["uuid"] == val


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
    op, num = (rule[:2], rule[2:]) if rule[:2] in (">=", "==") else ("==", rule)
    try:
        have = tuple(int(part) for part in str(seen).split("."))
        want = tuple(int(part) for part in str(num).split("."))
    except ValueError:
        return False
    return have >= want if op == ">=" else have[: len(want)] == want


def _variant(variants, arch, acc, seen, node, venv_of):
    reasons = []
    runtimes = node.get("runtimes") or ["host"]
    present = {ref for ref, info in (seen.get("images") or {}).items() if info is not None}
    for index, var in enumerate(variants):
        match = var["match"]
        venv = venv_of(var)
        venv_match = any(
            v.get("lock_sha256") == venv and v.get("python_version") == var.get("python", v.get("python_version"))
            for v in seen.get("venvs") or []
        )
        checks = (
            (match.get("arch") and match["arch"] != arch, f"arch {match.get('arch')} != {arch}"),
            (
                match.get("accelerator", acc) != acc and not (match.get("accelerator") == "none" and acc == "cpu"),
                f"accelerator {match.get('accelerator')} != {acc}",
            ),
            (
                not _cuda_ok(match.get("cuda"), seen.get("cuda") if acc == "nvidia" else None),
                f"cuda {match.get('cuda')} not met by {seen.get('cuda')}",
            ),
            (
                var["kind"] == "container" and ("container" not in runtimes or var["image"] not in present),
                "no container runtime or the image is not on the node",
            ),
            (var["kind"] == "venv" and "host" not in runtimes, "the node offers no host runtime"),
            (venv and not node.get("cache_root"), "no_cache_root (a provisioned venv lives under cache_root)"),
            (venv and not venv_match, f"venv_not_provisioned (lock {(venv or '')[:12]})"),
        )
        failure = next((msg for bad, msg in checks if bad), None)
        if failure is None:
            return index, None
        reasons.append(f"variant {index}: {failure}")
    return None, "; ".join(reasons) or "the runtime has no variant"


def _node_precheck(node, kind, caches, req_bridges):
    accs = node.get("accelerators") or ["cpu"]
    if kind == "gpu" and "nvidia" not in accs:
        return "the node offers no nvidia accelerator"
    if kind == "cpu" and "cpu" not in accs:
        return "the pool does not allow the cpu device of this node"
    if caches and not node.get("cache_root"):
        return "no_cache_root (the runtime has caches)"
    missing_bridges = [bridge for bridge in req_bridges if bridge not in (node.get("allow_bridges") or {})]
    if missing_bridges:
        return f"missing_bridge: {', '.join(missing_bridges)}"
    return None


def place(pool, need, variants, probe, *, venv_of, caches=(), target=None):
    reasons = []
    target = target_of(pool, target)
    kind = need.get("kind")
    if target and target["gpu"] and kind in ("cpu", "gpu"):
        if (kind == "cpu") != (target["gpu"][0] == "cpu"):
            msg = f"a {kind} stage cannot run on {target['gpu'][1]}"
            raise NoPlacement([{"node": str(target["node"]), "reason": msg}], "target_mismatch")
    req_bridges = sorted(need.get("bridges") or ())
    aimed_seen = False
    scanned = False

    for node in pool["nodes"]:
        name = node["name"]
        accs = node.get("accelerators") or ["cpu"]
        if target and target["node"] and name != target["node"]:
            continue
        pre = _node_precheck(node, kind, caches, req_bridges)
        if pre:
            reasons.append({"node": name, "reason": pre})
            continue
        images = sorted({v["image"] for v in variants if v["kind"] == "container"})
        try:
            seen = probe(node, images)
        except (RuntimeError, ValueError, OSError) as err:
            reasons.append({"node": name, "reason": f"probe failed: {err}"})
            continue
        arch = ARCH.get(seen["host"].get("machine"), seen["host"].get("machine"))
        host_gb = (seen["host"].get("memory_mib") or 0) / 1024
        if need.get("min_memory_gb", 0) > host_gb:
            reasons.append({"node": name, "reason": f"{host_gb:.1f} GB host memory < {need['min_memory_gb']} GB"})
            continue
        present_caches = {(c["name"], c["digest"]) for c in seen.get("caches") or []}
        missing_caches = sorted(c["name"] for c in caches if (c["name"], c["digest"]) not in present_caches)
        if missing_caches:
            reasons.append({"node": name, "reason": "cache_missing: " + ", ".join(missing_caches)})
            continue
        wanted = {"gpu": {"nvidia"}, "cpu": {"cpu"}}.get(kind, {"nvidia", "cpu"})
        scanned = True
        for dev in seen["devices"]:
            acc = dev["accelerator"]
            where = f"{name}/{dev['uuid']}"
            if acc not in wanted or acc not in accs:
                continue
            if target and target["gpu"]:
                if not _aimed(target, dev):
                    continue
                aimed_seen = True
            mib = str(dev.get("memory_mib") or "")
            mem_gb = int(mib) / 1024 if mib.isascii() and mib.isdigit() else None
            if acc == "nvidia" and dev["uuid"] not in (node.get("allow_gpus") or ()):
                reasons.append({"node": name, "device": where, "reason": "GPU not in allow_gpus"})
            elif acc == "nvidia" and need.get("min_vram_gb", 0) > 0 and (mem_gb or 0) < need["min_vram_gb"]:
                vram_txt = "unknown" if mem_gb is None else f"{mem_gb:.1f} GB"
                reasons.append(
                    {"node": name, "device": where, "reason": f"{vram_txt} VRAM < {need['min_vram_gb']} GB"}
                )
            elif acc == "cpu" and need.get("min_vram_gb", 0) > 0:
                reasons.append({"node": name, "device": where, "reason": "a cpu device has no VRAM"})
            else:
                idx, why = _variant(variants, arch, acc, seen, node, venv_of)
                if idx is None:
                    reasons.append({"node": name, "device": where, "reason": why})
                    continue
                var = variants[idx]
                is_container = var["kind"] == "container"
                image_id = (seen["images"].get(var["image"]) or {}).get("image_id") if is_container else None
                gpu_access = (var.get("gpu_access") or ("none" if acc == "cpu" else "cdi")) if is_container else None
                binding = {
                    "node": name,
                    "device": dev["uuid"],
                    "accelerator": acc,
                    "gpu_uuid": dev["uuid"] if acc == "nvidia" else None,
                    "variant": idx,
                    "mode": "test-double" if node.get("test_double") else "real",
                    "runtime": "container" if is_container else "host",
                    "image": var.get("image"),
                    "image_id": image_id,
                    "gpu_access": gpu_access,
                    "venv": venv_of(var),
                    "python_version": var.get("python"),
                    "limits": {
                        "max_input_bytes": node.get("max_input_bytes", MAX_BYTES),
                        "max_output_bytes": node.get("max_output_bytes", MAX_BYTES),
                    },
                }
                if req_bridges:
                    binding["bridges"] = req_bridges
                return binding
        if not any(entry["node"] == name for entry in reasons):
            suffix = f" for target {target['gpu'][1]}" if target and target["gpu"] else ""
            reasons.append({"node": name, "reason": f"no {kind or 'usable'} device reported{suffix}"})
    reason_code = "target_unknown" if target and target["gpu"] and scanned and not aimed_seen else "no_placement"
    raise NoPlacement(reasons, reason_code)
