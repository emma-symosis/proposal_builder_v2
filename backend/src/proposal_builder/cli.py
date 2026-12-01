"""Command-line entry point: `uv run pipeline <command>`.

pipeline steps                       which steps exist and which are built
pipeline config-check                validate config/*.yaml and list fact-sheet problems
pipeline run <rfp-folder>            run the pipeline on a folder of RFP files (stops at approvals)
pipeline run --resume <run-id>       continue a run after editing its approvals.yaml
pipeline library-check               list problems in the company library
pipeline library-build <folder>      build the real library from the team's master documents
pipeline search-eval                 compare library search methods / embedding models
pipeline report <trace-folder>       rebuild REPORT.md / metrics.json for a run
pipeline compare <runA> <runB>       side-by-side metrics (works on v1 and v2 traces)
pipeline scorecard <proposal>        grade a finished proposal (human, v1 or v2)
pipeline scorecard-compare <a> <b>…  side-by-side scorecards
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from proposal_builder.config import get_settings, load_business_config
from proposal_builder.llm import describe_failure
from proposal_builder.observability.report import load_metrics, write_report
from proposal_builder.observability.trace import new_run_id
from proposal_builder.pipeline.runner import PLANNED_STEPS, run_pipeline

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Symosis proposal builder v2")


@app.command()
def steps() -> None:
    """List the pipeline steps and whether each one is built yet."""
    for s in PLANNED_STEPS:
        gate = f"   → people decide: {s.gate.replace('_', ' ')}" if s.gate else ""
        typer.echo(f"{'✓ built    ' if s.stage else '· not built'}  {s.title}{gate}")


@app.command("config-check")
def config_check() -> None:
    """Validate the YAML config and list facts that need a person's attention."""
    settings = get_settings()
    cfg = load_business_config(settings.config_dir)  # raises with a clear message if invalid
    typer.echo(f"Config OK ({settings.config_dir})")
    typer.echo("\nModel per step:")
    for name in ["defaults", *cfg.pipeline.steps]:
        c = cfg.pipeline.for_step(name)
        typer.echo(f"  {name:<18} {c.model}  effort={c.effort}  max_tokens={c.max_tokens}  fallback={c.refusal_fallback}")
    problems = cfg.facts.problems()
    typer.echo(f"\nFact sheet: {len(problems)} item(s) need attention")
    for p in problems:
        typer.echo(f"  - {p}")


@app.command()
def run(
    rfp_folder: Annotated[
        Path | None,
        typer.Argument(exists=True, file_okay=False, help="Folder containing the RFP files (not needed with --resume)"),
    ] = None,
    label: Annotated[str | None, typer.Option(help="Pipeline label stamped on the trace, e.g. v2-baseline")] = None,
    until: Annotated[str | None, typer.Option(help="Stop after this step, e.g. 'ingest' (no AI calls)")] = None,
    resume: Annotated[str | None, typer.Option(help="Continue a stopped run (after editing its approvals.yaml)")] = None,
    approve_all: Annotated[bool, typer.Option(help="Sign both approval gates automatically — test runs only")] = False,
    allow_unapproved: Annotated[
        bool, typer.Option(help="Use library cards the team hasn't approved yet — test runs only, output marked TEST OUTPUT")
    ] = False,
    hold_out: Annotated[
        list[str] | None, typer.Option(help="A past proposal (library 'source_proposal') to hide from the writer; repeatable")
    ] = None,
    save_to: Annotated[
        Path | None,
        typer.Option(
            file_okay=False,
            help="When the run finishes, copy its proposal, to-do list and report into a new subfolder here "
            "(named <time>_<label>), e.g. tests/test_runs/test_02_iowa_state",
        ),
    ] = None,
) -> None:
    """Run the pipeline on the RFP files in a folder, stopping where people must decide."""
    settings = get_settings()
    if label:
        settings = settings.model_copy(update={"pipeline_label": label})
    if allow_unapproved:
        settings = settings.model_copy(update={"allow_unapproved_library": True})
    if until and until not in {s.name for s in PLANNED_STEPS}:
        raise typer.BadParameter(f"unknown step '{until}' — see `pipeline steps`")
    if rfp_folder is None and not resume:
        raise typer.BadParameter("give an RFP folder, or --resume <run-id>")
    run_id = resume or new_run_id()
    try:
        result = run_pipeline(
            rfp_folder,
            settings,
            until=until,
            run_id=run_id,
            resume=bool(resume),
            approve_all=approve_all,
            held_out=set(hold_out) if hold_out else None,
        )
    except Exception as exc:
        typer.secho(f"Run {run_id} stopped: {describe_failure(exc)}", fg="red", err=True)
        typer.echo(f"Finished steps are kept. To carry on: uv run pipeline run --resume {run_id}", err=True)
        typer.echo(f"Technical detail: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Run {result.run_id}: completed {', '.join(result.completed) or 'nothing'}")
    if result.reused:
        typer.echo(f"Reused from before (not re-run): {', '.join(result.reused)}")
    if result.waiting_for:
        typer.echo(f"Waiting for people — {result.message}")
        if result.trace_dir:
            typer.echo(f"Edit {result.trace_dir / 'approvals.yaml'}, then: uv run pipeline run --resume {result.run_id}")
    elif result.stopped_at:
        typer.echo(f"Stopped before '{result.stopped_at}'")
    if "export" in result.outputs:
        typer.echo(f"Proposal and to-do list: {result.outputs['export'].output_dir}")
    if result.trace_dir:
        typer.echo(f"Report: {result.trace_dir / 'REPORT.md'}")
    if save_to and "export" in result.outputs and result.trace_dir:
        dest = save_run_copy(Path(result.outputs["export"].output_dir), result.trace_dir, save_to, result.run_id, label)
        typer.echo(f"Copy saved in: {dest}")


def save_run_copy(output_dir: Path, trace_dir: Path, parent: Path, run_id: str, label: str | None) -> Path:
    """Copies a finished run's client files, to-do list and report into its own new subfolder
    of `parent`, named by start time and label (e.g. 20261125-151200_v2-reviewers)."""
    import json
    import shutil

    if not label and (trace_dir / "run.json").exists():
        label = json.loads((trace_dir / "run.json").read_text(encoding="utf-8")).get("pipelineLabel")
    stamp = run_id[:15] if run_id[:8].isdigit() else run_id
    dest = parent / f"{stamp}_{label}" if label else parent / stamp
    n = 2
    while dest.exists():
        dest = dest.with_name(f"{dest.name.rsplit('~', 1)[0]}~{n}")
        n += 1
    shutil.copytree(output_dir, dest)
    write_report(trace_dir)  # make sure the report includes the export step
    for name in ("REPORT.md", "metrics.json", "approvals.yaml"):
        if (trace_dir / name).exists():
            shutil.copy2(trace_dir / name, dest / name)
    (dest / "RUN.txt").write_text(f"run id: {run_id}\ntrace: {trace_dir}\n", encoding="utf-8")
    return dest


@app.command("library-check")
def library_check() -> None:
    """Load the company library and list what needs a person's attention."""
    from proposal_builder.library import library_problems, load_library, load_work_types

    settings = get_settings()
    lib = load_library(settings.library_dir)
    problems = library_problems(lib, load_work_types(settings.config_dir))
    typer.echo(f"Library: {lib.source}")
    typer.echo(
        f"{len(lib.people)} people · {len(lib.projects)} projects · {len(lib.methods)} method notes · "
        f"{len(lib.examples)} examples · {len(lib.sample_reports)} sample reports"
    )
    typer.echo(f"\n{len(problems)} item(s) need attention:")
    for p in problems:
        typer.echo(f"  - {p}")


@app.command("library-build")
def library_build(
    source: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="The '100 Content Library' folder")],
    out: Annotated[Path, typer.Option(help="Where to write library.yaml and BUILD_REPORT.md")] = Path("library/real"),
    only: Annotated[list[str] | None, typer.Option(help="Build only these parts: projects, people, methods")] = None,
    limit: Annotated[int, typer.Option(help="Only the first N records of each part (a cheap trial)")] = 0,
) -> None:
    """Build the real company library from the team's master documents (AI calls, ~$1-2)."""
    from proposal_builder.library.build import PARTS, build_library

    parts = tuple(only) if only else PARTS
    if bad := [p for p in parts if p not in PARTS]:
        raise typer.BadParameter(f"unknown part(s) {bad}; choose from {list(PARTS)}")
    settings = get_settings()
    config = load_business_config(settings.config_dir)
    lib, issues, run_id = build_library(source, out, settings, config, parts=parts, limit=limit)
    counts = f"{len(lib.people)} people · {len(lib.projects)} projects · {len(lib.methods)} method notes"
    typer.echo(f"{counts} → {out / 'library.yaml'}")
    problems = sum(len(v) for v in issues.by_card.values())
    typer.echo(f"{problems} problem(s) found by the code checks — see {out / 'BUILD_REPORT.md'}")
    typer.echo(f"AI calls: trace {run_id}. Every card is approved: false until a person checks it.")


@app.command("search-eval")
def search_eval(
    cases: Annotated[Path, typer.Option(exists=True, dir_okay=False, help="Test set of RFP phrases → expected cards")] = Path(
        "evals/library_search.yaml"
    ),
    model: Annotated[
        list[str] | None, typer.Option(help="Embedding model(s) to try; default: every candidate in config/search.yaml")
    ] = None,
) -> None:
    """Compare library search methods and local embedding models (free; models download once)."""
    from datetime import datetime

    from proposal_builder.library import load_library, load_work_types
    from proposal_builder.library.embeddings import Embedder, FastEmbedder, load_search_config
    from proposal_builder.library.search_eval import evaluate, load_cases, report_markdown

    settings = get_settings()
    cfg = load_search_config(settings.config_dir)
    lib = load_library(settings.library_dir)
    names = model or list(cfg.models)
    embedders: dict[str, Embedder] = {}
    for name in names:
        spec = cfg.models.get(name)
        if spec is None:
            raise typer.BadParameter(f"'{name}' is not listed under models: in config/search.yaml")
        typer.echo(f"Loading {name} (~{spec.size_mb} MB, downloaded once)…")
        embedders[name] = FastEmbedder(
            name, spec, models_dir=settings.data_dir / "models", cache_dir=settings.data_dir / "library-index"
        )
    test_cases = load_cases(cases)
    results = evaluate(lib, load_work_types(settings.config_dir), test_cases, embedders, cfg)
    text = report_markdown(results, test_cases, library=lib.source, case_file=str(cases))
    out_dir = settings.data_dir / "evals"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"search-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.write_text(text, encoding="utf-8")
    typer.echo(text.split("## Misses")[0])
    typer.echo(f"Full report: {out}")


@app.command("survey")
def survey_cmd(
    root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Folder tree of RFP files")],
) -> None:
    """Run the file readers over every RFP file under a folder (no AI calls) and write a summary."""
    from datetime import datetime

    from proposal_builder.pipeline.survey import survey, survey_markdown

    settings = get_settings()
    rows = survey(root)
    out_dir = settings.data_dir / "surveys"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"survey-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.write_text(survey_markdown(root, rows), encoding="utf-8")
    statuses: dict[str, int] = {}
    for r in rows:
        statuses[r.doc.status] = statuses.get(r.doc.status, 0) + 1
    typer.echo(f"{len(rows)} files: " + ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())))
    typer.echo(f"Summary: {out}")


@app.command()
def score(
    trace_folder: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="A run's trace folder")],
    answer_key: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="evals/<rfp>.yaml")],
) -> None:
    """Score a run's solicitation map against an answer key; writes SCORE.md and score.json into the trace."""
    from proposal_builder.pipeline.scoring import latest_map, load_key, score_map, score_markdown

    result = score_map(latest_map(trace_folder), load_key(answer_key))
    (trace_folder / "SCORE.md").write_text(score_markdown(result), encoding="utf-8")
    (trace_folder / "score.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    for section, (found, total) in result.totals().items():
        typer.echo(f"{section:<20} {found}/{total}")
    typer.echo(f"Details: {trace_folder / 'SCORE.md'}")


@app.command()
def report(trace_folder: Annotated[Path, typer.Argument(exists=True, file_okay=False)]) -> None:
    """Rebuild REPORT.md and metrics.json for a trace folder."""
    write_report(trace_folder)
    typer.echo(f"Wrote {trace_folder / 'REPORT.md'}")


@app.command()
def compare(run_a: Path, run_b: Path) -> None:
    """Compare two runs' metrics side by side. Accepts trace folders or metrics.json paths,
    from v1 (proposal_builder/.../data/pipeline-traces) or v2."""
    a, b = load_metrics(run_a), load_metrics(run_b)
    keys = list(dict.fromkeys([*a, *b]))

    def fmt(v: object) -> str:
        return "—" if v is None else str(v)

    rows = []
    for k in keys:
        va, vb = a.get(k), b.get(k)
        delta = ""
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and not isinstance(va, bool):
            d = vb - va
            delta = f"+{d}" if d > 0 else str(d)
        rows.append((k, fmt(va), fmt(vb), delta))
    head = ("metric", f"A ({fmt(a.get('pipelineLabel'))})", f"B ({fmt(b.get('pipelineLabel'))})", "B − A")
    widths = [max(len(r[i]) for r in [head, *rows]) for i in range(4)]
    for r in [head, tuple("-" * w for w in widths), *rows]:
        typer.echo("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)))


@app.command("scorecard")
def scorecard_cmd(
    proposal: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="The proposal to grade (.docx, .pdf, .md, .txt)")],
    label: Annotated[str, typer.Option(help="Name shown in comparisons, e.g. human, v1, v2-run3")],
    rfp_run: Annotated[
        Path | None, typer.Option(exists=True, file_okay=False, help="v2 trace folder with Steps 1–2 for the same RFP")
    ] = None,
    case: Annotated[
        Path | None,
        typer.Option(exists=True, dir_okay=False, help="The RFP's test case: evals/<rfp>.yaml (client name, scope numbers)"),
    ] = None,
    client: Annotated[list[str] | None, typer.Option(help="Client name or acronym (repeatable); adds to the test case's")] = None,
    review: Annotated[
        bool, typer.Option(help="Also run the AI reviewer on every must-have requirement (paid, ~$0.30–0.60)")
    ] = False,
) -> None:
    """Grade a finished proposal: structure, client focus, facts, leftover notes, length —
    and with --review, whether each must-have requirement is answered."""
    from datetime import datetime

    from proposal_builder.observability.trace import trace_run
    from proposal_builder.pipeline.base import build_llm
    from proposal_builder.pipeline.scoring import load_key
    from proposal_builder.scorecard import card as sc
    from proposal_builder.scorecard.checks import ScopeNumber
    from proposal_builder.scorecard.models import load_rules

    settings = get_settings()
    cfg = load_business_config(settings.config_dir)
    rules = load_rules(settings.config_dir)
    smap, ingest = sc.load_rfp_outputs(rfp_run) if rfp_run else (None, None)
    if review and smap is None:
        raise typer.BadParameter("--review needs --rfp-run (a trace folder with the Step 2 map to grade against)")
    names: list[str] = list(client or [])
    scope: list[ScopeNumber] = []
    if case:
        key = load_key(case)
        names = list(dict.fromkeys([*key.client_names, *names]))
        scope = [ScopeNumber(id=s.id, match=s.match) for s in key.scope_numbers]

    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{label}"
    out_root = settings.data_dir / "scorecards"
    note = {"rfp_run": str(rfp_run) if rfp_run else None, "case": str(case) if case else None}

    def build(**extra: object) -> sc.Scorecard:
        return sc.build_scorecard(
            proposal,
            label=label,
            rules=rules,
            config=cfg,
            smap=smap,
            ingest=ingest,
            client_names=names,
            scope_numbers=scope,
            inputs_note=note,
            **extra,  # type: ignore[arg-type]
        )

    if review:
        # Traced like a pipeline run, so the reviewer's prompts, answers and cost are kept.
        with trace_run(run_id, out_root, label=f"scorecard-{label}", enabled=settings.trace_enabled) as run:
            card = build(llm=build_llm(settings, cfg), prompts_dir=settings.prompts_dir)
        out = run.dir if run else out_root / run_id
    else:
        card = build()
        out = out_root / run_id
    sc.save(card, out)
    c = card.counts()
    typer.echo(f"{card.label}: {c['pass']} pass · {c['warn']} warn · {c['fail']} fail")
    for x in card.checks:
        if x.status in ("fail", "warn"):
            typer.echo(f"  {x.status:<4}  {x.label}: {x.value}  (target {x.target or '—'})")
    typer.echo(f"Details: {out / 'SCORECARD.md'}")


@app.command("scorecard-compare")
def scorecard_compare(
    scorecards: Annotated[list[Path], typer.Argument(exists=True, help="Scorecard folders or scorecard.json files")],
    out: Annotated[Path | None, typer.Option(help="Also write the comparison to this Markdown file")] = None,
) -> None:
    """Side-by-side table of several scorecards (e.g. human vs v1 vs v2 on the same RFP)."""
    from proposal_builder.scorecard import card as sc

    text = sc.compare_markdown([sc.load(p) for p in scorecards])
    typer.echo(text)
    if out:
        out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    app()
