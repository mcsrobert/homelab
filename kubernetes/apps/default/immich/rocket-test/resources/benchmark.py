"""Compare Immich's image encoders on the NPU, through ort-rocket, with the CPU.

Searches a public photo set in English and Dutch, then keeps the NPU busy. Each finding is a RESULT line of JSON.
"""

import gc
import json
import os
import string
import sys
import time
import traceback
import zipfile
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image
from tokenizers import Tokenizer

WORK = Path(os.environ.get("WORK", "/work"))
PHOTOS = int(os.environ["PHOTOS"])
SOAK_SECONDS = int(os.environ["SOAK_SECONDS"])
MODELS = {"ViT-B-16-SigLIP2__webli": 224, "ViT-L-16-SigLIP2-256__webli": 256}
A76_CORES = {4, 5, 6, 7}
THREADS = len(A76_CORES)


def report(kind, **values):
    print("RESULT", json.dumps({"kind": kind, **values}, allow_nan=False), flush=True)


def kib(path, field):
    return next(int(line.split()[1]) for line in Path(path).read_text().splitlines() if line.startswith(field))


def rss_mib():
    return kib("/proc/self/status", "VmRSS:") // 1024


def cpu_session(path):
    options = ort.SessionOptions()
    options.intra_op_num_threads = THREADS
    return ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])


def npu_session(path, device, feed):
    options = ort.SessionOptions()
    options.intra_op_num_threads = THREADS
    # ort-rocket only recognizes the encoder in the unoptimized graph.
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_provider_for_devices([device], {})
    options.enable_profiling = True
    options.profile_file_prefix = "/tmp/profile"
    session = ort.InferenceSession(path, options)
    session.run(None, {"image": feed})
    profile = Path(session.end_profiling())
    nodes = [event for event in json.loads(profile.read_text()) if event.get("cat") == "Node"]
    profile.unlink()
    micros = {}
    for node in nodes:
        provider = node["args"].get("provider")
        if provider:
            micros[provider] = micros.get(provider, 0) + node["dur"]
    # The encoder falls back to the CPU without an error.
    if micros.get("rocket", 0) < 0.5 * sum(micros.values()):
        raise RuntimeError(f"the encoder did not run on the NPU: {micros}")
    return session, micros


def run(session, name, feed):
    vector = session.run(None, {name: feed})[0][0].astype(np.float64)
    norm = np.linalg.norm(vector)
    if not (np.isfinite(norm) and norm > 0):
        raise RuntimeError(f"the embedding is empty or not finite: norm {norm}")
    return vector / norm


def embed(session, name, feeds):
    vectors, millis = [], []
    cpu = time.process_time()
    for feed in feeds:
        start = time.perf_counter()
        vectors.append(run(session, name, feed))
        millis.append((time.perf_counter() - start) * 1000)
    cpu = time.process_time() - cpu
    return np.stack(vectors), {
        "median_ms": round(float(np.median(millis)), 1),
        "p95_ms": round(float(np.percentile(millis, 95)), 1),
        "per_second": round(1000 * len(millis) / sum(millis), 2),
        "cpu_seconds_per_run": round(cpu / len(millis), 3),
        "rss_mib": rss_mib(),
    }


def nchw(photo):
    return np.ascontiguousarray(photo.transpose(0, 3, 1, 2), dtype=np.float32)


def ranking(captions, photos):
    return np.argsort(-(captions @ photos.T), axis=1, kind="stable")


def recall(order):
    rank = np.argmax(order == np.arange(len(order))[:, None], axis=1)
    return {f"recall_at_{k}": round(100 * float(np.mean(rank < k)), 2) for k in (1, 5, 10)}


def load_photos(keys, size):
    for key in keys:
        with Image.open(WORK / "images" / f"{key}.jpg") as image:
            resized = image.convert("RGB").resize((size, size), Image.Resampling.BICUBIC)
        yield np.asarray(resized)[None]


def load_captions(rows, language):
    tokenizer = Tokenizer.from_file(str(WORK / "tokenizer.json"))
    tokenizer.enable_padding(length=64, pad_token="<pad>", pad_id=tokenizer.token_to_id("<pad>"))
    tokenizer.enable_truncation(max_length=64)
    strip = str.maketrans("", "", string.punctuation)
    for row in rows:
        text = " ".join(row[language]["caption"][0].split()).translate(strip).lower()
        yield np.array([tokenizer.encode(text).ids], dtype=np.int32)


def compare(model, size, rows, device):
    # ort-rocket leaves this thread pinned to one core, which later CPU sessions would inherit.
    os.sched_setaffinity(0, A76_CORES)
    folder = WORK / model
    photos = list(load_photos([row["image/key"] for row in rows], size))

    session = cpu_session(folder / "visual/orig.onnx")
    session.run(None, {"image": photos[0]})
    reference, speed = embed(session, "image", photos)
    report("speed", model=model, device="cpu", input="image", **speed)
    del session
    gc.collect()

    captions = {}
    session = cpu_session(folder / "textual/model.onnx")
    for language in ("en", "nl"):
        captions[language], speed = embed(session, "text", list(load_captions(rows, language)))
        report("speed", model=model, device="cpu", input=language, **speed)
    del session
    gc.collect()

    available = kib("/proc/meminfo", "MemAvailable:")
    start = time.perf_counter()
    session, micros = npu_session(folder / "visual/adapted.onnx", device, nchw(photos[0]))
    report(
        "npu-session",
        model=model,
        load_seconds=round(time.perf_counter() - start, 1),
        node_memory_mib=(available - kib("/proc/meminfo", "MemAvailable:")) // 1024,
        profile_micros=micros,
    )
    for photo in photos[:10]:
        session.run(None, {"image": nchw(photo)})
    result, speed = embed(session, "image", map(nchw, photos))
    report("speed", model=model, device="npu", input="image", **speed)

    cosine = np.sum(reference * result, axis=1)
    report(
        "embeddings",
        model=model,
        cosine_min=float(cosine.min()),
        cosine_p1=float(np.percentile(cosine, 1)),
        cosine_mean=float(cosine.mean()),
    )
    for language, vectors in captions.items():
        cpu, npu = ranking(vectors, reference), ranking(vectors, result)
        shared = [len(np.intersect1d(a, b)) for a, b in zip(cpu[:, :10], npu[:, :10])]
        report(
            "search",
            model=model,
            language=language,
            cpu=recall(cpu),
            npu=recall(npu),
            same_first_result=round(100 * float(np.mean(cpu[:, 0] == npu[:, 0])), 2),
            shared_top_10=round(10 * float(np.mean(shared)), 2),
        )
    return session, photos, result


def soak(model, session, photos, expected):
    begin = mark = time.monotonic()
    done, since, worst = 0, 0, 1.0
    while time.monotonic() - begin < SOAK_SECONDS:
        index = done % len(photos)
        cosine = float(run(session, "image", nchw(photos[index])) @ expected[index])
        if not cosine > 0.999:
            raise RuntimeError(f"embedding {index} changed after {done} runs: cosine {cosine}")
        worst = min(worst, cosine)
        done += 1
        now = time.monotonic()
        if now - mark >= min(600, SOAK_SECONDS / 3):
            report(
                "soak",
                model=model,
                minutes=round((now - begin) / 60),
                runs=done,
                per_second=round((done - since) / (now - mark), 2),
                cosine_min=worst,
                rss_mib=rss_mib(),
            )
            mark, since = now, done
    report("soak-done", model=model, runs=done, cosine_min=worst, rss_mib=rss_mib())


def finish(failed):
    report("done", failed=failed)
    # ort-rocket crashes at interpreter exit if a session outlives its library.
    sys.stdout.flush()
    os._exit(1 if failed else 0)


def main():
    ort.register_execution_provider_library("rocket", str(WORK / "build/libonnxruntime_rocket.so"))
    device = next(device for device in ort.get_ep_devices() if device.ep_name == "rocket")
    with zipfile.ZipFile(WORK / "captions.zip") as archive:
        rows = [json.loads(line) for line in archive.read("captions.jsonl").decode().splitlines()[:PHOTOS]]
    report("start", node=os.environ.get("NODE_NAME"), photos=len(rows), onnxruntime=ort.__version__)

    # Find out whether the NPU works before the long CPU runs.
    model, size = next(iter(MODELS.items()))
    try:
        npu_session(WORK / model / "visual/adapted.onnx", device, np.zeros((1, 3, size, size), dtype=np.float32))
    except Exception:
        traceback.print_exc()
        finish(["npu"])

    failed, last = [], None
    for model, size in MODELS.items():
        last = None
        gc.collect()
        try:
            last = (model, *compare(model, size, rows, device))
        except Exception:
            traceback.print_exc()
            failed.append(model)
    if last:
        try:
            soak(*last)
        except Exception:
            traceback.print_exc()
            failed.append("soak")
    finish(failed)


if __name__ == "__main__":
    main()
