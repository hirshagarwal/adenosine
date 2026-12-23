"""Structured reports use line numbers instead of transcript and query text."""
from math import ceil
from statistics import mean, median


def summarize(cases):
    timings = sorted(c["ms"] for c in cases)
    return dict(n=len(cases), top1=mean(c["rank"] == 1 for c in cases),
                top5=mean(c["rank"] > 0 for c in cases),
                complete=mean(c["complete"] for c in cases),
                mrr=mean(1 / c["rank"] if c["rank"] else 0 for c in cases),
                p50=median(timings), p95=timings[ceil(.95 * len(cases)) - 1],
                tokens=mean(c["tokens"] for c in cases))


def compare(result, baseline):
    if result["corpus_sha256"] != baseline.get("corpus_sha256"):
        raise ValueError("Baseline corpus differs. Use the same JSONL file for both runs.")
    changes = {}
    for mode, cases in result["modes"].items():
        if mode not in baseline["modes"]:
            continue
        before = baseline["modes"][mode]
        if [c["case"] for c in cases] != [c["case"] for c in before]:
            raise ValueError("Baseline questions differ")
        old, new = summarize(before), summarize(cases)
        diff = {k: new[k] - old[k] for k in ("top1", "top5", "complete", "mrr", "p95")}
        diff["gained"] = [c["case"] for b, c in zip(before, cases) if not b["rank"] and c["rank"]]
        diff["lost"] = [c["case"] for b, c in zip(before, cases) if b["rank"] and not c["rank"]]
        changes[mode] = diff
    if not changes:
        raise ValueError("Baseline has no matching search modes")
    return changes


def failures(result):
    errors = []
    if result["integrity"] != "ok" or result["broken"]:
        errors.append("Archive integrity check failed")
    for mode, cases in result["modes"].items():
        failed = [c["case"] for c in cases if not all(c["checks"].values())]
        if failed:
            errors.append(f"{mode} visibility checks failed on {', '.join(failed)}")
        if summarize(cases)["top5"] < result["min_hit5"]:
            errors.append(f"{mode} fell below the {result['min_hit5']:.1%} Hit@5 target")
    return errors


def markdown(result):
    lines = [
        "# Adenosine transcript evaluation", "",
        f"**{result['sources']:,} transcripts · {result['passages']:,} passages · "
        f"{result['questions']:,} questions**", "",
        "## Run", "",
        f"- {result['utc']} · Python {result['python']} · SQLite {result['sqlite']}",
        f"- Corpus `{result['corpus_sha256']}`",
        f"- {result['input']}",
        f"- Archive setup took {result['setup_s']:.3f} s.",
    ]
    if "model" in result:
        lines += [f"- Encoder `{result['model']}`",
                  f"- Vector indexing took {result['embed_s']:.3f} s."]
    if result.get("skip"):
        lines.append(f"- {result['skip']}")
    lines += ["", "## Retrieval", "",
              "| Mode | Hit@1 | Hit@5 | All@5 | MRR@5 | Median ms | p95 ms | Tokens/query |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for mode, cases in result["modes"].items():
        s = summarize(cases)
        lines.append(f"| {mode} | {s['top1']:.1%} | {s['top5']:.1%} | {s['complete']:.1%} "
                     f"| {s['mrr']:.3f} | {s['p50']:.2f} | {s['p95']:.2f} | {s['tokens']:.0f} |")
    lines += ["", "Hit counts any expected passage. All requires every expected passage. "
              "MRR averages the reciprocal of the first relevant rank, scoring misses as zero. "
              "Timings cover direct search only. Tokens estimate returned excerpt text.", "",
              "## By question type", "",
              "| Type | Mode | Questions | Hit@1 | Hit@5 | All@5 | MRR@5 | p95 ms |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    groups = sorted({c["category"] for cases in result["modes"].values() for c in cases})
    for group in groups:
        for mode, cases in result["modes"].items():
            s = summarize([c for c in cases if c["category"] == group])
            lines.append(f"| {group} | {mode} | {s['n']} | {s['top1']:.1%} | {s['top5']:.1%} "
                         f"| {s['complete']:.1%} | {s['mrr']:.3f} | {s['p95']:.2f} |")
    if "changes" in result:
        lines += ["", "## Change from baseline", "", f"Compared with the run at {result['baseline_utc']}. "
                  "Rate differences use percentage points.", "",
                  "| Mode | Hit@1 | Hit@5 | All@5 | MRR@5 | p95 ms | Gained hits | Lost hits |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for mode, d in result["changes"].items():
            lines.append(f"| {mode} | {100*d['top1']:+.2f} | {100*d['top5']:+.2f} | "
                         f"{100*d['complete']:+.2f} | {d['mrr']:+.3f} | {d['p95']:+.2f} | "
                         f"{len(d['gained'])} | {len(d['lost'])} |")
        for mode, d in result["changes"].items():
            if d["lost"]:
                lines += ["", f"Lost {mode} hits on {', '.join(d['lost'][:20])} (up to 20 shown)."]
    target = f"{result['min_hit5']:.1%}" if result["min_hit5"] else "unset"
    lines += ["", "## Checks", "",
              f"SQLite integrity **{result['integrity']}** · Broken records **{result['broken']}** · "
              f"Minimum Hit@5 **{target}**", "",
              "| Mode | Check | Passed | Tested |", "| --- | --- | ---: | ---: |"]
    for mode, cases in result["modes"].items():
        for check in sorted({k for c in cases for k in c["checks"]}):
            flags = [c["checks"][check] for c in cases if check in c["checks"]]
            lines.append(f"| {mode} | {check} | {sum(flags)} | {len(flags)} |")
    errors = failures(result)
    lines += ["", *([f"- **FAIL** {e}" for e in errors] or ["All configured checks passed."]),
              "", "## Cases to inspect", "",
              "Case numbers give the JSONL line and question. Passage numbers give the line "
              "and passage. Both start at one. The JSON file contains all ranks and checks.", ""]
    for mode, cases in result["modes"].items():
        review = [c for c in cases if c["rank"] != 1 or not c["complete"]]
        review.sort(key=lambda c: (bool(c["rank"]), c["complete"], -c["rank"]))
        lines += [f"### {mode} · {len(review)} cases", ""]
        if not review:
            lines += ["All queries ranked a target first and returned every target.", ""]
            continue
        lines += ["Up to 15 cases are shown, starting with misses.", "",
                  "| Case | Type | First hit | Expected | Returned in order |",
                  "| --- | --- | ---: | --- | --- |"]
        for c in review[:15]:
            lines.append(f"| {c['case']} | {c['category']} | {c['rank'] or 'miss'} | "
                         f"{', '.join(c['expected'])} | {', '.join(c['found']) or 'none'} |")
        lines.append("")
    return "\n".join(lines)
