"""Placement: stage need x pool policy x node probe -> one binding or NoPlacement (I5, no fallback).

MODULE_VERSION 1.3 (1.2: unknown VRAM refused for min_vram_gb; 1.3: enforce requires.bridges vs allow_bridges)
"""

MODULE_VERSION = "1.3"
ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
MAX_BYTES = 8 * 1024 ** 3

class NoPlacement(RuntimeError):
    def __init__(self, reasons, reason="no_placement"):
        self.reason, self.reasons = reason, reasons
        super().__init__(f"{reason}: " + "; ".join(f"{r['node']}: {r['reason']}" for r in reasons))

def target_of(pool, target):
    if not target: return None
    if not isinstance(target, dict) or set(target) - {"node", "gpu"}:
        raise NoPlacement([{"node": "-", "reason": "target has only node and gpu"}], "target_unknown")
    node, gpu = target.get("node"), target.get("gpu")
    if node is None and gpu is None: return None
    if node is not None and node not in [n["name"] for n in pool["nodes"]]:
        raise NoPlacement([{"node": str(node), "reason": "not a node of the pool"}], "target_unknown")
    if gpu is None: return {"node": node, "gpu": None}
    if isinstance(gpu, bool) or not isinstance(gpu, (int, str)) or (isinstance(gpu, int) and gpu < 0) or (isinstance(gpu, str) and not gpu.strip()):
        raise NoPlacement([{"node": str(node), "reason": f"bad gpu {gpu!r}"}], "target_unknown")
    if isinstance(gpu, int) or (gpu.isascii() and gpu.isdigit()):
        nvidia = [n["name"] for n in pool["nodes"] if "nvidia" in (n.get("accelerators") or ())]
        if node is None and len(nvidia) > 1:
            raise NoPlacement([{"node": ",".join(nvidia), "reason": "a gpu index needs --node"}], "ambiguous_target")
        return {"node": node, "gpu": ("index", str(int(gpu)))}
    return {"node": node, "gpu": ("cpu", "cpu0") if gpu == "cpu0" else ("uuid", gpu)}

def _aimed(target, dev):
    k, v = target["gpu"]
    return dev["accelerator"] == "cpu" if k == "cpu" else (dev["accelerator"] == "nvidia" and str(dev.get("index")) == v) if k == "index" else dev["uuid"] == v

def node_of(pool, name):
    for node in pool["nodes"]:
        if node["name"] == name: return node
    raise KeyError(f"no node {name} in the pool")

def _cuda_ok(rule, seen):
    if not rule: return True
    if not seen: return False
    op, num = (rule[:2], rule[2:]) if rule[:2] in (">=", "==") else ("==", rule)
    have, want = tuple(int(x) for x in seen.split(".")), tuple(int(x) for x in num.split("."))
    return have >= want if op == ">=" else have[:len(want)] == want

def _variant(variants, arch, acc, seen, node, venv_of):
    reasons, runtimes = [], node.get("runtimes") or ["host"]
    present = {ref for ref, info in (seen.get("images") or {}).items() if info is not None}
    for i, var in enumerate(variants):
        m, venv = var["match"], venv_of(var)
        checks = (
            (m.get("arch") and m["arch"] != arch, f"arch {m.get('arch')} != {arch}"),
            (m.get("accelerator", acc) != acc and not (m.get("accelerator") == "none" and acc == "cpu"), f"accelerator {m.get('accelerator')} != {acc}"),
            (not _cuda_ok(m.get("cuda"), seen.get("cuda") if acc == "nvidia" else None), f"cuda {m.get('cuda')} not met by {seen.get('cuda')}"),
            (var["kind"] == "container" and ("container" not in runtimes or var["image"] not in present), "no container runtime or the image is not on the node"),
            (var["kind"] == "venv" and "host" not in runtimes, "the node offers no host runtime"),
            (venv and not node.get("cache_root"), "no_cache_root (a provisioned venv lives under cache_root)"),
            (venv and not any(v.get("lock_sha256") == venv and v.get("python_version") == var.get("python", v.get("python_version")) for v in seen.get("venvs") or []), f"venv_not_provisioned (lock {(venv or '')[:12]})"),
        )
        fail = next((msg for bad, msg in checks if bad), None)
        if fail is None: return i, None
        reasons.append(f"variant {i}: {fail}")
    return None, "; ".join(reasons) or "the runtime has no variant"

def _node_precheck(node, kind, caches, req_bridges):
    accs = node.get("accelerators") or ["cpu"]
    if kind == "gpu" and "nvidia" not in accs: return "the node offers no nvidia accelerator"
    if kind == "cpu" and "cpu" not in accs: return "the pool does not allow the cpu device of this node"
    if caches and not node.get("cache_root"): return "no_cache_root (the runtime has caches)"
    missing_b = [b for b in req_bridges if b not in (node.get("allow_bridges") or {})]
    return f"missing_bridge: {', '.join(missing_b)}" if missing_b else None

def place(pool, need, variants, probe, *, venv_of, caches=(), target=None):
    reasons, target, kind = [], target_of(pool, target), need.get("kind")
    if target and target["gpu"] and kind in ("cpu", "gpu") and (kind == "cpu") != (target["gpu"][0] == "cpu"):
        raise NoPlacement([{"node": str(target["node"]), "reason": f"a {kind} stage cannot run on {target['gpu'][1]}"}], "target_mismatch")
    req_bridges, aimed_seen, scanned = sorted(need.get("bridges") or ()), False, False
    for node in pool["nodes"]:
        name, accs = node["name"], node.get("accelerators") or ["cpu"]
        if target and target["node"] and name != target["node"]: continue
        pre = _node_precheck(node, kind, caches, req_bridges)
        if pre:
            reasons.append({"node": name, "reason": pre})
            continue
        try: seen = probe(node, sorted({v["image"] for v in variants if v["kind"] == "container"}))
        except (RuntimeError, ValueError, OSError) as err:
            reasons.append({"node": name, "reason": f"probe failed: {err}"})
            continue
        arch, host_gb = ARCH.get(seen["host"].get("machine"), seen["host"].get("machine")), (seen["host"].get("memory_mib") or 0) / 1024
        if need.get("min_memory_gb", 0) > host_gb:
            reasons.append({"node": name, "reason": f"{host_gb:.1f} GB host memory < {need['min_memory_gb']} GB"})
            continue
        present_c = {(c["name"], c["digest"]) for c in seen.get("caches") or []}
        missing_c = sorted(c["name"] for c in caches if (c["name"], c["digest"]) not in present_c)
        if missing_c:
            reasons.append({"node": name, "reason": "cache_missing: " + ", ".join(missing_c)})
            continue
        wanted, scanned = {"gpu": {"nvidia"}, "cpu": {"cpu"}}.get(kind, {"nvidia", "cpu"}), True
        for dev in seen["devices"]:
            acc, where = dev["accelerator"], f"{name}/{dev['uuid']}"
            if acc not in wanted or acc not in accs: continue
            if target and target["gpu"]:
                if not _aimed(target, dev): continue
                aimed_seen = True
            mib = str(dev.get("memory_mib") or "")
            mem_gb = int(mib) / 1024 if mib.isascii() and mib.isdigit() else None
            if acc == "nvidia" and dev["uuid"] not in (node.get("allow_gpus") or ()):
                reasons.append({"node": name, "device": where, "reason": "GPU not in allow_gpus"})
            elif acc == "nvidia" and need.get("min_vram_gb", 0) > 0 and (mem_gb or 0) < need["min_vram_gb"]:
                reasons.append({"node": name, "device": where, "reason": f"{'unknown' if mem_gb is None else f'{mem_gb:.1f} GB'} VRAM < {need['min_vram_gb']} GB"})
            elif acc == "cpu" and need.get("min_vram_gb", 0) > 0:
                reasons.append({"node": name, "device": where, "reason": "a cpu device has no VRAM"})
            else:
                idx, why = _variant(variants, arch, acc, seen, node, venv_of)
                if idx is None:
                    reasons.append({"node": name, "device": where, "reason": why})
                    continue
                var, cont = variants[idx], variants[idx]["kind"] == "container"
                return {"node": name, "device": dev["uuid"], "accelerator": acc, "gpu_uuid": dev["uuid"] if acc == "nvidia" else None,
                        "variant": idx, "mode": "test-double" if node.get("test_double") else "real", "runtime": "container" if cont else "host",
                        "image": var.get("image"), "image_id": (seen["images"].get(var["image"]) or {}).get("image_id") if cont else None,
                        "gpu_access": (var.get("gpu_access") or ("none" if acc == "cpu" else "cdi")) if cont else None,
                        "venv": venv_of(var), "python_version": var.get("python"), **({"bridges": req_bridges} if req_bridges else {}),
                        "limits": {"max_input_bytes": node.get("max_input_bytes", MAX_BYTES), "max_output_bytes": node.get("max_output_bytes", MAX_BYTES)}}
        if not any(r["node"] == name for r in reasons):
            reasons.append({"node": name, "reason": f"no {kind or 'usable'} device reported" + (f" for target {target['gpu'][1]}" if target and target["gpu"] else "")})
    raise NoPlacement(reasons, "target_unknown" if target and target["gpu"] and scanned and not aimed_seen else "no_placement")
