"""Figures for the proposal, drawn by code from checked data only.

The Starter Kit asks for 3–5 useful visuals. The AI never draws a picture and never supplies
a number for one:

- **The work at a glance** (Understanding, else the executive summary): key-figure tiles
  ("600 · live internal IP addresses"), from the client's own scope figures in Step 2. Only
  figures whose quote was found in the RFP, and whose number is in that quote, are used;
  rule thresholds (a dollar limit for a pricing agreement) aren't the size of the work and
  are skipped.
- **Team** (Proposed Team): one tile per person, from the approved plan.
- **Hours by person** (Proposed Team): a bar chart, only when a person has set every
  team member's hours at the plan approval.
- **Past work at a glance** (Past Performance): one tile per chosen project, from the
  library cards.
- **Delivery timeline** (the schedule section): a week-by-week chart of the phases the
  writer set out. The writer lists the phases with their weeks next to its text; code
  checks that every phase is named in the text, that its weeks are in the text, and that
  the timeline fits the contract period from Step 2. A timeline that fails a check is left
  out (a wrong figure is worse than none), and the reason goes on the to-do list.

The style follows the GVI MDR proposal (Nov 2026): navy and slate tiles with white
capitals, teal accents, a light grid for the timeline. Each figure is a PNG in the run's
output folder, inserted after its section's text in the Word and PDF files, and its data
is kept so the whole-proposal reviewer and people can check it.
"""

from __future__ import annotations

import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # no screen: draw straight to files
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

from proposal_builder.models.proposal import DraftResult, Figure, Plan, TimelinePhase  # noqa: E402
from proposal_builder.models.solicitation import SolicitationMap  # noqa: E402
from proposal_builder.pipeline.base import PipelineContext  # noqa: E402
from proposal_builder.pipeline.readers.common import normalize_for_match  # noqa: E402

NAVY, SLATE, TEAL, GRID_BG, GRID_LINE = "#17324D", "#335F75", "#007D91", "#F5F8FA", "#D6E2E9"
TILES_PER_ROW = 4
DPI = 200
MAX_PHASES = 12
MAX_SCOPE_TILES = 8
# Scope figures that are rules about the bid, not the size of the work.
_NOT_SCOPE = re.compile(r"threshold|minimum|maximum|reference|certif|insurance|award|page limit|deadline", re.I)

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "eighteen": 18, "twenty-four": 24,
}  # fmt: skip


# ── drawing ─────────────────────────────────────────────────────────────────────────────


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def _fit(ax, renderer, x: float, y: float, text: str, size: float, width: float, *, bold: bool = False, lines: int = 1):  # noqa: ANN001, ANN202
    """Draws text centred at (x, y), wrapped onto up to `lines` lines and shrunk until it fits `width`
    (in axis units); cut short with "…" only as a last resort."""
    import textwrap

    px = ax.transData.transform((width, 0))[0] - ax.transData.transform((0, 0))[0]
    weight = "bold" if bold else "normal"
    for fs in (size, size - 0.75, size - 1.5, size - 2.25):
        for n in range(1, lines + 1):
            # The narrowest wrap that still fits on n lines.
            w = max(8, -(-len(text) // n))
            while len(textwrap.wrap(text, width=w)) > n:
                w += 1
            chunks = textwrap.wrap(text, width=w) or [""]
            t = ax.text(x, y, "\n".join(chunks), ha="center", va="center", color="white", fontsize=fs,
                        fontweight=weight, linespacing=1.15)  # fmt: skip
            if t.get_window_extent(renderer).width <= px:
                return
            t.remove()
    ax.text(x, y, _short(text, 24), ha="center", va="center", color="white", fontsize=size - 2.25, fontweight=weight)


def draw_tiles(tiles: list[tuple[str, str, str]], path: Path) -> None:
    """Rows of rounded tiles: a bold capital title and two lines beneath (GVI style)."""
    rows = [tiles[i : i + TILES_PER_ROW] for i in range(0, len(tiles), TILES_PER_ROW)]
    fig = plt.figure(figsize=(7.0, 1.55 * len(rows)), dpi=DPI)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_xlim(0, TILES_PER_ROW)
    ax.set_ylim(0, len(rows))
    ax.axis("off")
    renderer = fig.canvas.get_renderer()  # type: ignore[attr-defined]
    for r, row in enumerate(rows):
        y = len(rows) - r - 1
        offset = (TILES_PER_ROW - len(row)) / 2  # centre a short last row
        for c, (title, line1, line2) in enumerate(row):
            x = offset + c
            colour = NAVY if (r * TILES_PER_ROW + c) % 2 == 0 else SLATE
            ax.add_patch(
                FancyBboxPatch((x + 0.04, y + 0.06), 0.92, 0.88, boxstyle="round,pad=0,rounding_size=0.03", fc=colour, ec="none")
            )
            _fit(ax, renderer, x + 0.5, y + 0.69, title.upper(), 9.0, 0.84, bold=True, lines=2)
            if line2:
                _fit(ax, renderer, x + 0.5, y + 0.40, line1, 7.5, 0.84)
                _fit(ax, renderer, x + 0.5, y + 0.22, line2, 7.5, 0.84)
            else:  # one longer line, allowed to wrap
                _fit(ax, renderer, x + 0.5, y + 0.32, line1, 7.5, 0.84, lines=2)
    fig.savefig(path, dpi=DPI, facecolor="white")
    plt.close(fig)


def draw_timeline(phases: list[TimelinePhase], path: Path) -> None:
    """Week-by-week bars, alternating navy and teal, on a light grid (GVI style)."""
    weeks = max(p.end_week for p in phases)
    step = 1 if weeks <= 12 else 2 if weeks <= 26 else 4 if weeks <= 52 else 8
    fig, ax = plt.subplots(figsize=(7.0, 0.42 * len(phases) + 0.8), dpi=DPI)
    ax.set_facecolor(GRID_BG)
    for i, p in enumerate(phases):
        ax.barh(i, p.end_week - p.start_week + 1, left=p.start_week - 1, height=0.5, color=NAVY if i % 2 == 0 else TEAL)
    ax.set_yticks(range(len(phases)), [_short(p.name, 38) for p in phases], fontsize=8)
    ax.invert_yaxis()
    ticks = list(range(0, weeks, step))
    ax.set_xticks([t + 0.5 for t in ticks], [f"W{t + 1}" for t in ticks], fontsize=7.5)
    ax.xaxis.tick_top()
    ax.set_xlim(0, weeks)
    for t in range(weeks + 1):
        ax.axvline(t, color=GRID_LINE, linewidth=0.6, zorder=0)
    for side in ("top", "right", "bottom", "left"):
        ax.spines[side].set_visible(False)
    ax.tick_params(length=0)
    fig.tight_layout()
    fig.savefig(path, dpi=DPI, facecolor="white")
    plt.close(fig)


def draw_bars(labels: list[str], values: list[int], unit: str, path: Path) -> None:
    """Horizontal bars with their values written at the end."""
    fig, ax = plt.subplots(figsize=(7.0, 0.42 * len(labels) + 0.6), dpi=DPI)
    ax.barh(range(len(labels)), values, height=0.55, color=[NAVY if i % 2 == 0 else TEAL for i in range(len(labels))])
    ax.set_yticks(range(len(labels)), labels, fontsize=8)
    ax.invert_yaxis()
    top = max(values)
    for i, v in enumerate(values):
        ax.text(v + top * 0.01, i, f"{v:,} {unit}", va="center", fontsize=7.5, color=NAVY)
    ax.set_xlim(0, top * 1.18)
    ax.set_xticks([])
    for side in ("top", "right", "bottom", "left"):
        ax.spines[side].set_visible(False)
    ax.tick_params(length=0)
    fig.tight_layout()
    fig.savefig(path, dpi=DPI, facecolor="white")
    plt.close(fig)


# ── checks for the writer's timeline ────────────────────────────────────────────────────


def contract_weeks(smap: SolicitationMap) -> int | None:
    """The contract period in weeks, from Step 2's scope figures, if one is stated."""
    for f in smap.scope_facts:
        what = f"{f.what} {f.number}".lower()
        if not re.search(r"contract|term|period|performance|duration|engagement", what):
            continue
        m = re.search(r"(\d+|[a-z]+(?:-[a-z]+)?)\s*(month|week)", f"{f.number} {f.what}".lower())
        if not m:
            continue
        n = int(m.group(1)) if m.group(1).isdigit() else _NUMBER_WORDS.get(m.group(1))
        if n:
            return n * 52 // 12 + (1 if n * 52 % 12 else 0) if m.group(2) == "month" else n
    return None


def check_timeline(phases: list[TimelinePhase], text: str, limit_weeks: int | None) -> list[str]:
    """Why this timeline can't be drawn; empty when it can."""
    problems: list[str] = []
    if not 2 <= len(phases) <= MAX_PHASES:
        return [f"{len(phases)} phase(s); a timeline needs 2 to {MAX_PHASES}."]
    flat = normalize_for_match(text)
    numbers = set(re.findall(r"\d+", text))
    for p in phases:
        words = [w for w in re.findall(r"[a-z0-9]{4,}", normalize_for_match(p.name))]
        if not words or not all(w in flat for w in words):
            problems.append(f"phase '{p.name}' isn't named in the section's text")
        if p.start_week < 1 or p.end_week < p.start_week:
            problems.append(f"phase '{p.name}' has impossible weeks {p.start_week}–{p.end_week}")
        elif not {str(p.start_week), str(p.end_week)} <= numbers:
            problems.append(f"the weeks of '{p.name}' ({p.start_week}–{p.end_week}) aren't in the section's text")
    end = max(p.end_week for p in phases)
    if limit_weeks and end > limit_weeks:
        problems.append(f"it runs to week {end}, past the {limit_weeks}-week contract period")
    return problems


def _draft_text(d: DraftResult, key: str) -> str:
    sec = next((s for s in d.sections if s.key == key), None)
    if sec is None:
        return ""
    parts = []
    for b in sec.draft.blocks:
        parts += [b.text, *b.items, *[" ".join(r) for r in b.rows]]
    return "\n".join(parts)


# ── building them ───────────────────────────────────────────────────────────────────────


def scope_tiles(ctx: PipelineContext) -> list[tuple[str, str, str]]:
    """The client's scope figures that passed Step 2's checks, as (number, what) tiles."""
    result = ctx.outputs["solicitation_map"]
    ok = {q.item for q in result.checks.quotes if q.status in ("ok", "in_other_piece")}
    bad = {b.split(":")[0] for b in result.checks.scope_numbers_not_in_quote}
    tiles = []
    for i, f in enumerate(result.map.scope_facts, start=1):
        if f"Scope{i}" in ok and f"Scope{i}" not in bad and not _NOT_SCOPE.search(f.what) and f.number.strip():
            tiles.append((f.number.strip(), f.what[:1].upper() + f.what[1:], ""))
    return tiles[:MAX_SCOPE_TILES]


def build_figures(ctx: PipelineContext, plan: Plan, drafts: DraftResult) -> tuple[list[Figure], list[str]]:
    """Every figure this proposal gets, drawn into <output>/figures/, and notes on those left out."""
    smap: SolicitationMap = ctx.outputs["solicitation_map"].map
    lib = ctx.library
    folder = ctx.output_dir / "figures"
    folder.mkdir(parents=True, exist_ok=True)
    figures: list[Figure] = []
    notes: list[str] = []
    written = {d.key for d in drafts.sections}

    def label(work_types: list[str]) -> str:
        known = [ctx.work_types.work_types[w].label for w in work_types if w in ctx.work_types.work_types]
        return known[0] if known else ""

    def first(*kinds: str) -> str:
        """The first written section of the first kind present: where a figure goes. When the RFP
        prescribes the structure, the house kinds may be missing and the RFP's own sections take
        the figure (its staffing section for the team, its references for past work)."""
        for kind in kinds:
            hit = next((s.key for s in plan.sections if s.section_kind == kind and s.key in written), None)
            if hit:
                return hit
        return ""

    team_home = first("team", "staff_bio")
    past_home = first("past_performance", "reference_entry")
    scope_home = first("understanding", "executive_summary", "methodology_workstream", "schedule") or next(
        (s.key for s in plan.sections if s.scope_fact_ids and s.key in written), ""
    )

    # The work at a glance.
    tiles = scope_tiles(ctx)
    home = next((s for s in plan.sections if s.key == scope_home), None)
    if len(tiles) >= 2 and home is not None:
        path = folder / f"{home.key}-scope.png"
        draw_tiles(tiles, path)
        figures.append(
            Figure(
                key=home.key,
                kind="scope",
                title=f"The work at a glance: {smap.client_name or 'the client'}'s figures",
                file=str(path.relative_to(ctx.output_dir)),
                data=[{"figure": n, "what": w} for n, w, _ in tiles],
                source="the RFP's own scope figures (Step 2), each found in its quote",
            )  # fmt: skip
        )

    for s in plan.sections:
        if s.key not in written:
            continue
        if s.key == team_home and plan.staff:
            tiles, data = [], []
            for a in plan.staff:
                role_on_bid = a.reasons[0].split(":", 1)[0] if a.reasons and ":" in a.reasons[0] else ""
                if role_on_bid.strip().lower() == a.role.strip().lower():
                    role_on_bid = ""
                tiles.append((a.name, a.role, role_on_bid))
                data.append({"name": a.name, "title": a.role, "role on this bid": role_on_bid})
            path = folder / f"{s.key}-team.png"
            draw_tiles(tiles, path)
            figures.append(Figure(key=s.key, kind="team", title="The proposed team", file=str(path.relative_to(ctx.output_dir)),
                                  data=data, source="the approved plan"))  # fmt: skip
            if len(plan.staff) >= 2 and all(a.hours > 0 for a in plan.staff):
                path = folder / f"{s.key}-hours.png"
                draw_bars([a.name for a in plan.staff], [a.hours for a in plan.staff], "h", path)
                figures.append(
                    Figure(
                        key=s.key,
                        kind="hours",
                        title=f"Planned hours by team member ({sum(a.hours for a in plan.staff):,} in total)",
                        file=str(path.relative_to(ctx.output_dir)),
                        data=[{"name": a.name, "hours": a.hours} for a in plan.staff],
                        source="hours approved at the plan approval",
                    )  # fmt: skip
                )
        if s.key == past_home and plan.projects:
            tiles, data = [], []
            for p in plan.projects:
                j = lib.project(p.project_id)
                if j is None:
                    continue
                sector = j.industry[:1].upper() + j.industry[1:]
                tiles.append((j.client, label(j.work_types) or sector, " · ".join(x for x in (sector, j.period) if x)))
                data.append({"client": j.client, "work": label(j.work_types), "sector": j.industry, "period": j.period})
            if tiles:
                path = folder / f"{s.key}-past-work.png"
                draw_tiles(tiles, path)
                figures.append(Figure(key=s.key, kind="past_work", title="Selected past work at a glance",
                                      file=str(path.relative_to(ctx.output_dir)), data=data,
                                      source="the library's project cards"))  # fmt: skip

        d = next((x for x in drafts.sections if x.key == s.key), None)
        if d and d.draft.timeline:
            problems = check_timeline(d.draft.timeline, _draft_text(drafts, s.key), contract_weeks(smap))
            if problems:
                notes.append(f"Timeline for {s.number} {s.heading} left out: " + "; ".join(problems) + ".")
                continue
            path = folder / f"{s.key}-timeline.png"
            draw_timeline(d.draft.timeline, path)
            figures.append(
                Figure(
                    key=s.key,
                    kind="timeline",
                    title="Delivery timeline",
                    file=str(path.relative_to(ctx.output_dir)),
                    data=[p.model_dump() for p in d.draft.timeline],
                    source="the phases and weeks in this section's text, checked by code",
                )  # fmt: skip
            )
    return figures, notes


def figure_text(f: Figure) -> str:
    """A figure in words, for the whole-proposal reviewer."""
    if f.kind == "timeline":
        items = "; ".join(f"{p['name']} weeks {p['start_week']}–{p['end_week']}" for p in f.data)
    else:
        items = "; ".join(", ".join(f"{k} {v}" for k, v in row.items() if v) for row in f.data)
    return f"[Figure — {f.title}: {items}]"


def numbered(plan: Plan, figures: list[Figure]) -> dict[str, list[tuple[int, Figure]]]:
    """Figures by section, numbered 1, 2, 3… in reading order."""
    out: dict[str, list[tuple[int, Figure]]] = {}
    n = 0
    for s in plan.sections:
        for f in figures:
            if f.key == s.key:
                n += 1
                out.setdefault(s.key, []).append((n, f))
    return out
