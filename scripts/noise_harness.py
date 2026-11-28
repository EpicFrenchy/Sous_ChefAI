"""Noise robustness + latency report (``make voice-report``) -> docs/voice_report.md.

Runs the real VAD -> endpointer -> faster-whisper -> intent stages on synthesized user speech
(Piper voice en_US-ryan-medium, not the assistant's voice) mixed with synthetic kitchen noise.
Needs ``make models``. Takes several minutes on CPU; use ``--phrases 12`` for a quick run.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.domain.events import Intent, VoiceCommand  # noqa: E402
from app.engine.machine import initial_state, step  # noqa: E402
from app.recipes.loader import find_recipe, load_recipe  # noqa: E402
from app.voice.endpointer import EndpointConfig  # noqa: E402
from app.voice.harness import (  # noqa: E402
    NOISES,
    Sample,
    SampleResult,
    UserVoice,
    make_noise,
    mix,
    noise_only_triggers,
    percentile,
    run_sample,
)
from app.voice.models import TEST_USER_VOICES  # noqa: E402
from app.voice.normalize import normalize_for_speech, split_sentences  # noqa: E402
from app.voice.stt.base import SttContext  # noqa: E402
from app.voice.stt.whisper_local import FasterWhisperSTT  # noqa: E402
from app.voice.tts.piper_local import PiperTTS  # noqa: E402

SNRS = [20.0, 10.0, 5.0, 0.0]
PHRASES = ROOT / "backend" / "tests" / "intent_phrases.yaml"
REPORT = ROOT / "docs" / "voice_report.md"


def pick_phrases(n: int, seed: int = 0) -> list[dict[str, Any]]:
    """Stratified sample (round-robin over intents) of non-ASR phrases."""
    data = [d for d in yaml.safe_load(PHRASES.read_text())["phrases"] if d["category"] != "asr"]
    by_intent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in data:
        by_intent[d["intent"]].append(d)
    rng = random.Random(seed)
    for v in by_intent.values():
        rng.shuffle(v)
    out: list[dict[str, Any]] = []
    while len(out) < n and any(by_intent.values()):
        for k in sorted(by_intent):
            if by_intent[k] and len(out) < n:
                out.append(by_intent[k].pop())
    return out


def build_samples(phrases: list[dict[str, Any]], voices: list[UserVoice]) -> list[Sample]:
    """Clean + each noise at each SNR, for every test voice."""
    noises = {k: make_noise(k, 30.0) for k in NOISES}
    samples = []
    for voice in voices:
        for d in phrases:
            speech = voice.say(d["text"])
            conds: list[tuple[str, float | None]] = [("clean", None)] + [(k, s) for k in NOISES for s in SNRS]
            for kind, snr in conds:
                audio, s0, s1 = mix(speech, noises.get(kind), snr)
                samples.append(Sample(d["text"], d["intent"], d.get("slot"), kind, snr, audio, s0, s1, voice.voice))
    return samples


def run_all(samples: list[Sample], stt: FasterWhisperSTT, ctx: SttContext, ep: EndpointConfig | None = None) -> list[SampleResult]:
    """Run every sample, with a progress line."""
    out = []
    t0 = time.time()
    for i, s in enumerate(samples, 1):
        out.append(run_sample(s, stt.transcribe_sync, ctx, ep))
        if i % 50 == 0:
            print(f"  {i}/{len(samples)} ({time.time() - t0:.0f}s)", flush=True)
    return out


def summarize(results: list[SampleResult]) -> dict[tuple[str, float | None], dict[str, float]]:
    """Per (noise, SNR) metrics."""
    groups: dict[tuple[str, float | None], list[SampleResult]] = defaultdict(list)
    for r in results:
        groups[(r.sample.noise, r.sample.snr_db)].append(r)
    out = {}
    for key, rs in groups.items():
        errs = sum(r.word_errors for r in rs)
        words = sum(r.ref_words for r in rs)
        out[key] = {
            "n": len(rs),
            "wer": errs / words,
            "intent": sum(r.intent_ok for r in rs) / len(rs),
            "missed": sum(r.missed for r in rs) / len(rs),
            "split": sum(r.utterances > 1 for r in rs) / len(rs),
            "false": sum(r.false_triggers for r in rs) / len(rs),
        }
    return out


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def by_snr(summary: dict[tuple[str, float | None], dict[str, float]], metric: str) -> dict[float, float]:
    """Average a metric over noise kinds per SNR."""
    acc: dict[float, list[float]] = defaultdict(list)
    for (kind, snr), m in summary.items():
        if kind != "clean" and snr is not None:
            acc[snr].append(m[metric])
    return {snr: float(np.mean(v)) for snr, v in acc.items()}


def latency(results: list[SampleResult], recipe_name: str = "chocolate_chip_cookies") -> dict[str, Any]:
    """End of speech -> first assistant audio, from measured stage times (clean samples).

    endpoint delay (from audio) + STT (measured) + intent (measured) + engine step (measured) +
    TTS of the reply's first sentence (measured, Piper, uncached) + browser scheduling (20 ms,
    the player's fixed lead; WebSocket on localhost is sub-millisecond).
    """
    recipe = load_recipe(find_recipe(recipe_name))
    tts = PiperTTS()
    tts.synthesize_sync("warm up", "en_US-joe-medium", 1.0)
    state = initial_state(recipe)
    state, _ = step(state, VoiceCommand(intent=Intent.START, ts_mono=0.0))
    replies = [split_sentences(s.spoken_text.replace("{", "").replace("}", ""))[0] for s in recipe.steps]
    rows = []
    for i, r in enumerate(r for r in results if r.sample.noise == "clean" and r.stt_ms is not None):
        t = time.perf_counter()
        step(state, VoiceCommand(intent=Intent.DONE, ts_mono=10.0 + i))
        engine_ms = (time.perf_counter() - t) * 1000
        t = time.perf_counter()
        tts.synthesize_sync(normalize_for_speech(replies[i % len(replies)]), "en_US-joe-medium", 1.0)
        tts_ms = (time.perf_counter() - t) * 1000
        parts = {
            "endpoint": float(r.endpoint_delay_ms or 0),
            "stt": float(r.stt_ms or 0),
            "intent": float(r.intent_ms or 0),
            "engine": engine_ms,
            "tts_first": tts_ms,
            "browser": 20.0,
        }
        parts["total"] = sum(parts.values())
        rows.append(parts)
    return {k: (percentile([r[k] for r in rows], 50), percentile([r[k] for r in rows], 95)) for k in rows[0]}


def write_report(cfg: dict[str, Any], base: list[SampleResult], experiments: dict[str, dict[str, Any]], noise_only: dict[str, dict[str, float]], lat: dict[str, Any], lat_400: dict[str, Any] | None) -> None:
    """Render docs/voice_report.md."""
    s = summarize(base)
    clean = s[("clean", None)]
    L: list[str] = []
    L.append("# Voice pipeline report: noise robustness and latency\n")
    L.append(f"Generated by `make voice-report` ({cfg['phrases']} phrases × {len(TEST_USER_VOICES)} voices × {1 + len(NOISES) * len(SNRS)} conditions = {len(base)} clips, "
             f"STT `faster-whisper {cfg['whisper']}` int8 on {cfg['cpu']} CPU threads, Silero VAD, end silence {cfg['end_silence']} ms). "
             "User speech is synthesized with test-only Piper voices (not the assistant voice); noise is synthetic (see `app/voice/harness.py`).\n")
    L.append("## Honest caveats\n")
    L.append("- **Synthetic speech and synthetic noise.** One TTS voice is cleaner and more uniform than real people (accents, mumbling, distance from the mic). The noise generators approximate spectra, not real recordings. Expect real-world results to be **worse** than this table, especially at low SNR.")
    L.append("- No room reverb and no browser processing: the browser's noise suppression and AGC would help in practice, and reverb would hurt.")
    L.append("- The phrases come from the labeled intent set (clean, polite and filler categories), which the rule parser was written against.")
    L.append("- Two test-only voices (`en_US-ryan-medium`, `en_US-amy-medium`), rendered naturally once per phrase and cached outside the repo so reruns are reproducible. **Results depend strongly on the voice** (see below): some synthetic voices mispronounce short words. An earlier version zeroed Piper's noise for determinism, and that flattened audio made 'pause' sound like 'test'.\n")
    L.append("## By test voice\n")
    L.append("| Voice | Clean intent accuracy | Clean WER | Noisy intent accuracy (all noises, all SNRs) | Noisy WER |")
    L.append("|---|---|---|---|---|")
    for v, (c, n) in cfg["per_voice"].items():
        L.append(f"| {v} | {pct(c['intent'])} | {pct(c['wer'])} | {pct(n['intent'])} | {pct(n['wer'])} |")
    L.append("")
    L.append("## Clean speech\n")
    L.append(f"WER {pct(clean['wer'])}, intent accuracy **{pct(clean['intent'])}**, missed utterances {pct(clean['missed'])}, split {pct(clean['split'])}.\n")
    L.append("## By noise type and SNR\n")
    L.append("| Noise | SNR | WER | Intent accuracy | Missed | Split | Extra triggers per clip |")
    L.append("|---|---|---|---|---|---|---|")
    for kind in NOISES:
        for snr in SNRS:
            m = s[(kind, snr)]
            L.append(f"| {kind} | {snr:.0f} dB | {pct(m['wer'])} | {pct(m['intent'])} | {pct(m['missed'])} | {pct(m['split'])} | {m['false']:.2f} |")
    L.append("\n### Averaged over noise types\n")
    L.append("| SNR | WER | Intent accuracy | Missed |")
    L.append("|---|---|---|---|")
    w, a, mi = by_snr(s, "wer"), by_snr(s, "intent"), by_snr(s, "missed")
    for snr in SNRS:
        L.append(f"| {snr:.0f} dB | {pct(w[snr])} | {pct(a[snr])} | {pct(mi[snr])} |")
    L.append("\n## Noise alone (no speech)\n")
    L.append("Each noise played alone at −25 dBFS. *Utterances* are VAD/endpointer triggers; *commands* are triggers that STT + the parser turned into a non-unknown intent, which the system would act on.\n")
    L.append("| Noise | Minutes | Utterances | Commands |")
    L.append("|---|---|---|---|")
    for kind, m in noise_only.items():
        L.append(f"| {kind} | {m['minutes']:.1f} | {m['utterances']:.0f} | {m['commands']:.0f} |")
    L.append("\n## Tuning experiments\n")
    L.append("Run on the same clips at 5 dB and 0 dB SNR, where differences show, unless noted.\n")
    L.append("| Variant | WER | Intent accuracy | Missed | Notes |")
    L.append("|---|---|---|---|---|")
    for name, e in experiments.items():
        L.append(f"| {name} | {pct(e['wer'])} | {pct(e['intent'])} | {pct(e['missed'])} | {e.get('note', '')} |")
    L.append("\n## Latency (V7b): end of speech → first assistant audio\n")
    L.append("From measured stage times on the clean clips. *endpoint* = end of speech until the endpointer fires (dominated by the end-silence setting); *tts_first* = Piper synthesis of the reply's first sentence (uncached; cached phrases cost ~0); *browser* = the player's fixed 20 ms scheduling lead.\n")
    L.append("| Stage | p50 (ms) | p95 (ms) |")
    L.append("|---|---|---|")
    for k, (p50, p95) in lat.items():
        L.append(f"| {'**total**' if k == 'total' else k} | {p50:.0f} | {p95:.0f} |")
    L.append("")
    target = "met" if lat["total"][0] < 1500 else "**missed**"
    L.append(f"Target: p50 < 1500 ms for deterministic commands, **{target}** (p50 {lat['total'][0]:.0f} ms, p95 {lat['total'][1]:.0f} ms).")
    if lat_400:
        L.append(f"With `end_silence_ms=400`: p50 {lat_400['total'][0]:.0f} ms, p95 {lat_400['total'][1]:.0f} ms (see the tuning table for its accuracy cost).")
    L.append("\nNot included: network latency for a remote server (here, browser and server on one machine), and audio-device output latency (typically 10-40 ms).\n")
    L.append("## Limits (stated plainly)\n")
    for line in cfg["limits"]:
        L.append(f"- {line}")
    REPORT.write_text("\n".join(L) + "\n")
    print(f"wrote {REPORT.relative_to(ROOT)}")


def subset_metrics(results: list[SampleResult]) -> dict[str, float]:
    """Pooled metrics over a result list."""
    words = sum(r.ref_words for r in results)
    return {
        "wer": sum(r.word_errors for r in results) / words,
        "intent": sum(r.intent_ok for r in results) / len(results),
        "missed": sum(r.missed for r in results) / len(results),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--phrases", type=int, default=48)
    ap.add_argument("--whisper", default="base.en")
    ap.add_argument("--skip-experiments", action="store_true")
    args = ap.parse_args(argv)
    recipe = load_recipe(find_recipe("chocolate_chip_cookies"))
    ctx = SttContext.for_step(recipe)
    stt = FasterWhisperSTT(args.whisper)
    stt.transcribe_sync(np.zeros(16000, np.float32), ctx)  # warm up
    voices = [UserVoice(v) for v in TEST_USER_VOICES]
    phrases = pick_phrases(args.phrases)
    print(f"{len(phrases)} phrases x {len(voices)} voices -> synthesizing clips")
    samples = build_samples(phrases, voices)
    print(f"{len(samples)} clips: baseline run")
    base = run_all(samples, stt, ctx)
    s = summarize(base)

    experiments: dict[str, dict[str, Any]] = {}
    hard = [x for x in samples if x.snr_db is not None and x.snr_db <= 5]
    base_hard = [r for r in base if r.sample.snr_db is not None and r.sample.snr_db <= 5]
    experiments["baseline (prompt + hotwords, start 0.5, end silence 500)"] = subset_metrics(base_hard)
    lat_400 = None
    if not args.skip_experiments:
        print("experiment: hotwords only (no initial prompt)")
        hot_ctx = SttContext(hotwords=ctx.hotwords, prompt="")
        experiments["hotwords only, no prompt"] = subset_metrics(run_all(hard, stt, hot_ctx))
        clean_only = [x for x in samples if x.noise == "clean"]
        hc = subset_metrics(run_all(clean_only, stt, hot_ctx))
        bc = subset_metrics([r for r in base if r.sample.noise == "clean"])
        experiments["hotwords only, no prompt (clean)"] = {**hc, "note": f"baseline on clean: WER {pct(bc['wer'])}, intent {pct(bc['intent'])}"}
        print("experiment: VAD start threshold 0.65")
        ep = EndpointConfig(start_threshold=0.65)
        experiments["VAD start threshold 0.65"] = subset_metrics(run_all(hard, stt, ctx, ep))
        print("experiment: end silence 400 ms (clean + 10 dB)")
        mid = [x for x in samples if x.snr_db in (None, 10.0)]
        r400 = run_all(mid, stt, ctx, EndpointConfig(end_silence_ms=400))
        base_mid = [r for r in base if r.sample.snr_db in (None, 10.0)]
        m400 = subset_metrics(r400)
        mb = subset_metrics(base_mid)
        m400["note"] = f"clean + 10 dB only; baseline on same clips: WER {pct(mb['wer'])}, intent {pct(mb['intent'])}"  # type: ignore[assignment]
        experiments["end silence 400 ms"] = m400
        lat_400 = latency(r400)
    print("noise-only runs")
    noise_only = {k: noise_only_triggers(k, 60.0, -25.0, stt.transcribe_sync, ctx) for k in NOISES}
    print("latency")
    lat = latency(base)

    a = by_snr(s, "intent")
    usable = [snr for snr in SNRS if a[snr] >= 0.9]
    floor = min(usable) if usable else None
    limits = [
        f"Intent accuracy is {pct(s[('clean', None)]['intent'])} on clean synthetic speech and averages {', '.join(f'{pct(a[x])} at {x:.0f} dB' for x in SNRS)} across the four noises.",
        (f"Accuracy stays at or above 90% down to {floor:.0f} dB SNR on average; below that it drops quickly." if floor is not None
         else "Accuracy is below 90% at every tested SNR on average; treat noisy use as unreliable."),
        "Worst noise type: " + min(NOISES, key=lambda k: s[(k, 0.0)]["intent"]) + " (see the table).",
        "A failed recognition mostly becomes 'unknown' (the assistant asks again), not a wrong command; the confirmation step protects skip/back/stop.",
        "Real kitchens, real voices and distance from the microphone will be worse than this synthetic benchmark. Re-run with your own recordings before trusting these numbers.",
    ]
    per_voice = {}
    for v in TEST_USER_VOICES:
        rs = [r for r in base if r.sample.voice == v]
        per_voice[v] = (subset_metrics([r for r in rs if r.sample.noise == "clean"]), subset_metrics([r for r in rs if r.sample.noise != "clean"]))
    cfg = {"per_voice": per_voice, "phrases": len(phrases), "whisper": args.whisper, "cpu": 4, "end_silence": 500, "limits": limits}
    write_report(cfg, base, experiments, noise_only, lat, lat_400)
    return 0


if __name__ == "__main__":
    sys.exit(main())
