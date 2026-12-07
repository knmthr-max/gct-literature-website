#!/usr/bin/env python3
"""Process one user-controlled batch of pending historical-backlog papers.

Each invocation is the "Go" signal: it pulls the next --batch-size rows with
relevance_status IS NULL, newest publication year first, and stops. Nothing
else runs until this is invoked again, so token spend is entirely under the
caller's control.

For that one batch, a single Claude Code call judges GCT relevance and
writes a bilingual summary, a Japanese title translation (title_ja), and a
full Japanese abstract translation (abstract_ja) -- combining what would
otherwise be several separate AI passes, since this scale makes a strict
propose/apply gate impractical. Terminology is kept consistent with
the glossary at <data repo>/data/reference/terminology/terminology_ja.md (--glossary), embedded directly in the
prompt. A missing glossary is an error, never a silent fallback (--no-glossary opts out explicitly).
title_ja is generated (not just summary_ja) because assets/app.js uses it
as the actual page heading in Japanese mode, distinct from summary_ja which
renders as a separate description -- all 65 already-published entries have
it, so new entries need it too for consistent display. Category tags are
NOT asked of the AI either:
they are computed deterministically from the MEDLINE publication-type field
via the same classify() used by scripts/import_medline.py, for zero extra
cost and consistency with the already-published 65 entries.

The AI verdict directly sets relevance_status (relevant -> kept, uncertain
-> needs_review, not_relevant -> excluded) rather than going through a
separate decisions-file approval step -- at backlog scale, reviewing every
batch by hand isn't practical. This stays reversible: any row's
relevance_status/relevance_note can be corrected later with a direct
sqlite3 UPDATE, same as any other field. A short digest of the batch's
not_relevant/uncertain calls is printed after each run so it can be skimmed.

Usage:
    python3 scripts/process_batch.py --claude \
      --db-dir /path/to/gct-literature-data/data/master \
      --batch-size 25

The backlog is sharded into one SQLite file per era (see gct_db.py's
SHARDS); this walks shards newest-first and pulls pending rows from each in
turn until --batch-size is reached, so "newest first" holds across shard
boundaries too.

--refill-missing-translations switches to a second mode: instead of pending
rows, it pulls already-'kept' rows whose ai_title_ja/ai_abstract_ja are
still empty (batches run before those fields existed) and fills in just
those two fields via a smaller, cheaper prompt -- relevance/summaries/
relevance_status are left untouched.

A paper the AI judges cns_gct (a germ cell tumor primary to the central nervous system: out of scope, but labelled
separately so the set can be collected later) is treated like not_relevant: excluded, no abstract_ja, and
relevance_note = CNS_NOTE, and an English summary only (no summary_ja).

A paper the AI judges not_relevant gets no abstract_ja (stored empty): those rows are hidden on the
site, and translating every abstract before knowing the verdict would spend roughly a fifth of the
output on text nobody reads. The model may also leave the summaries empty for such a paper (title_ja and the
reason are always written), so if a human later
flips it to kept, --refill-missing-translations fills the abstract_ja and the missing summaries.

Rows with no abstract (blank, or MEDLINE's literal "No abstract available.")
are the one exception in both modes: there is no source text to summarize
or translate, so the AI is only asked for relevance and title_ja, and
ai_summary_en/ai_summary_ja/ai_abstract_ja are set here to fixed "no
abstract" sentinels instead -- asking the model anyway just invites content
grounded in nothing but the title. The sentinels are the same ones
the former TSV pipeline (removed 2026-10; see git history)
already use, and being non-empty they also keep refill from re-selecting
these rows forever and let export_publish_review.py pick them up.
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
PIPELINE_DIR = ROOT / "programs" / "literature_pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))
import glossary as glossary_lib  # noqa: E402

from import_medline import classify  # noqa: E402
import study_design  # noqa: E402
from gct_db import connect, json_load, existing_shard_paths  # noqa: E402

# "cns_gct": a germ cell tumor that arises primarily in the central nervous system. It is out of scope for this
# site (editorial decision 2026-10) but kept as its own label instead of "not_relevant", so those papers can be
# collected later (e.g. for a dedicated CNS-GCT site). Like not_relevant it ends up excluded.
RELEVANCE_VALUES = ("relevant", "uncertain", "not_relevant", "cns_gct")
DEFAULT_STATUS = {"relevant": "kept", "uncertain": "needs_review", "not_relevant": "excluded", "cns_gct": "excluded"}
CNS_NOTE = "対象外: 脳・脊髄原発の胚細胞腫瘍(編集方針 2026-10)"  # relevance_note of every excluded CNS-GCT paper
GLOSSARY_RELATIVE = pathlib.Path("reference") / "terminology" / "terminology_ja.md"  # under the data dir (db-dir/..)


def default_glossary_path(db_dir):
    return db_dir.parent / GLOSSARY_RELATIVE


def load_glossary(path):
    """The glossary text, or "" for an explicit --no-glossary (path None). A missing file is an error."""
    if path is None:
        return ""
    if not path.is_file():
        raise SystemExit(f"Glossary not found: {path}. Pass --glossary PATH, or --no-glossary to run without one.")
    return path.read_text(encoding="utf-8")


def glossary_terms(text):
    """Number of table rows (terms) in the glossary."""
    return sum(1 for line in text.splitlines()
               if line.startswith("|") and not re.match(r"^\|\s*(英語|-+)", line))


def glossary_id(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8] if text else ""

DOMAIN_NOTE = (
    "This website curates literature specifically about germ cell tumors (GCT): "
    "testicular, ovarian, and extragonadal germ cell tumors, teratoma (mature/immature), "
    "seminoma/dysgerminoma, yolk sac tumor, choriocarcinoma, embryonal carcinoma, mixed "
    "germ cell tumor, gonadoblastoma, and closely related tumor markers (AFP, hCG, LDH) "
    "and their management, in pediatric or adult patients. Gestational trophoblastic "
    "disease (hydatidiform mole, invasive mole, gestational choriocarcinoma, placental "
    "site trophoblastic tumor, placental site nodule, and related placental-site lesions) "
    "is ALSO treated as relevant/related content on this site -- even though it is "
    "genetically placental in origin, not a true germ-cell-derived tumor -- as long as "
    "that disease is the actual subject of the paper (this is an established editorial "
    "policy for this site, not a judgment call to re-derive). Judge it not_relevant only "
    "when it is a mere incidental mention. A paper about an unrelated tumor type, an "
    "animal/plant/veterinary study using 'teratoma' in a non-oncologic sense, or one that "
    "only mentions GCT (or the gestational trophoblastic disease spectrum above) in "
    "passing (e.g. in a differential diagnosis list, or as an unrelated tool/cell-line "
    "control) without it being a subject of the paper, is not relevant. "
    "OUT OF SCOPE (editorial decision, 2026-10): germ cell tumors that arise primarily in the central "
    "nervous system -- intracranial (pineal, suprasellar/neurohypophyseal, basal ganglia, thalamus, "
    "ventricles, cerebellum, etc.) or intraspinal -- such as intracranial germinoma or intracranial "
    "teratoma. Judge a paper cns_gct (not not_relevant: it is kept as a separate label) when such a primary "
    "CNS germ cell tumor is its subject. "
    "These are STILL relevant: brain/CNS metastases of a germ cell tumor that arose elsewhere, "
    "neurological complications of a non-CNS germ cell tumor (e.g. anti-NMDA receptor encephalitis "
    "with an ovarian teratoma), and papers on germ cell tumors of all sites in which CNS tumors are "
    "only one part."
)

NO_ABSTRACT_SUMMARY_EN = "No abstract available."
NO_ABSTRACT_JA = "Abstractなし"
# MEDLINE puts this literal text in AB for some records instead of leaving it blank (one row
# in the backlog as of this writing). It is not source text, so it must not reach the model as
# if it were an abstract to translate/summarize.
ABSTRACT_PLACEHOLDERS = {"no abstract available", "abstract not available"}

# Seconds before the first retry, doubled for each one after. Most call_claude failures are
# transient (overload/rate limiting); retrying immediately just pays for the same failure again.
RETRY_BACKOFF_SECONDS = 15


def source_abstract(row):
    """The row's abstract, or "" if it has none (blank or a MEDLINE placeholder)."""
    text = row["abstract"] or ""
    if text.strip().strip("[].").strip().lower() in ABSTRACT_PLACEHOLDERS | {""}:
        return ""
    return text


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _append_cost_log(cost_log_path, batch_id, papers, model, cost_usd, glossary=""):
    entry = {"batch_id": batch_id, "papers": papers, "model": model, "cost_usd": cost_usd}
    if glossary:
        entry["glossary"] = glossary_id(glossary)  # which glossary version this batch's translations used
    with cost_log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    cumulative = sum(
        json.loads(line)["cost_usd"]
        for line in cost_log_path.read_text(encoding="utf-8").splitlines() if line.strip()
    )
    print(f"cumulative_cost_usd (from {cost_log_path.name}): {cumulative:.4f}")


def terminology_note(glossary="", rows=()):
    """Prompt text with only the glossary terms that occur in these rows' English title/abstract."""
    if not glossary:
        return ""
    texts = []
    for row in rows:
        texts += [row["title"], source_abstract(row)]
        try:
            texts.append(row["ai_summary_en"])
        except (KeyError, IndexError):
            pass
    return glossary_lib.render_note(glossary_lib.terms_in(glossary_lib.parse(glossary), texts))


def claude_schema():
    return {
        "type": "object",
        "properties": {
            "papers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pmid": {"type": "string"},
                        "relevance": {"type": "string", "enum": list(RELEVANCE_VALUES)},
                        "relevance_reason": {"type": "string"},
                        "summary_en": {"type": "string"},
                        "summary_ja": {"type": "string"},
                        "title_ja": {"type": "string"},
                        "abstract_ja": {"type": "string"},
                        "study_design": {"type": "string", "enum": study_design.DESIGN_ENUM},
                    },
                    "required": [
                        "pmid", "relevance", "relevance_reason",
                        "summary_en", "summary_ja", "title_ja", "abstract_ja", "study_design",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["papers"],
        "additionalProperties": False,
    }


# Rows --refill-missing-translations works on: kept, but missing a translation or a summary. A summary is only
# ever missing on a row the AI judged not_relevant (nothing but the reason and title_ja was written) that a human
# later flipped to kept.
REFILL_WHERE = (
    "relevance_status = 'kept' AND ("
    "ai_title_ja IS NULL OR ai_title_ja = '' OR ai_abstract_ja IS NULL OR ai_abstract_ja = '' "
    "OR ai_summary_ja IS NULL OR ai_summary_ja = '' OR ai_summary_en IS NULL OR ai_summary_en = '')"
)


def retranslate_schema():
    return {
        "type": "object",
        "properties": {"papers": {"type": "array", "items": {
            "type": "object",
            "properties": {"pmid": {"type": "string"}, "title_ja": {"type": "string"},
                           "abstract_ja": {"type": "string"}, "summary_ja": {"type": "string"}},
            "required": ["pmid", "title_ja", "abstract_ja", "summary_ja"], "additionalProperties": False}}},
        "required": ["papers"], "additionalProperties": False,
    }


def retranslate_prompt(rows, glossary=""):
    """Prompt for --retranslate: papers that are already translated, redone to follow the controlled terminology."""
    payload = [{"pmid": row["pmid"], "title": row["title"] or "", "abstract": source_abstract(row),
                "summary_en": row["ai_summary_en"] or ""} for row in rows]
    return (
        "Each paper below already has a Japanese translation, but it must be redone so that it follows the "
        "controlled terminology given further down (the same English term must always get the same Japanese "
        "wording). For each paper write title_ja: a natural, faithful Japanese translation of the title (it is "
        "displayed as the heading, so keep it a title). abstract_ja: a full, faithful Japanese translation of "
        "the abstract (not a summary; preserve its structure/sections); an empty string if the abstract is empty. "
        "summary_ja: a Japanese summary of 120-200 characters that conveys the same content as summary_en "
        "(an empty string if summary_en is empty); add no facts that are not in the source. Return exactly one "
        "result per pmid, for every pmid supplied. Return only a JSON object that conforms exactly to this JSON "
        "Schema; do not use Markdown fences:\n"
        + json.dumps(retranslate_schema(), ensure_ascii=False, separators=(",", ":"))
        + terminology_note(glossary, rows)
        + "\n\nINPUT PAPERS:\n" + json.dumps(payload, ensure_ascii=False)
    )


def refill_schema():
    return {
        "type": "object",
        "properties": {
            "papers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pmid": {"type": "string"},
                        "title_ja": {"type": "string"},
                        "abstract_ja": {"type": "string"},
                        "summary_en": {"type": "string"},
                        "summary_ja": {"type": "string"},
                    },
                    "required": ["pmid", "title_ja", "abstract_ja", "summary_en", "summary_ja"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["papers"],
        "additionalProperties": False,
    }


def refill_prompt(rows, glossary=""):
    """Prompt for --refill-missing-translations: these rows are already
    relevance_status='kept' (settled), so this only asks for the two fields
    that batches processed before title_ja/abstract_ja existed are missing --
    no relevance/summary regeneration, to keep cost down over ~6,600 rows."""
    payload = []
    for row in rows:
        payload.append({
            "pmid": row["pmid"],
            "title": row["title"] or "",
            "abstract": source_abstract(row),
            "needs_summary": not ((row["ai_summary_en"] or "").strip() and (row["ai_summary_ja"] or "").strip()),
        })
    return (
        "Each paper below was already confirmed relevant to this germ cell tumor (GCT) "
        "literature site. For each, write title_ja: a natural, faithful Japanese "
        "translation of the title (this is displayed as the paper's heading in Japanese "
        "mode, so keep it a title, not a sentence-form summary). Also write abstract_ja: "
        "a full, faithful Japanese translation of the abstract (not a summary -- translate "
        "the whole thing, preserving its structure/sections if it has them). If the "
        "abstract is empty, set abstract_ja to an empty string. For papers with needs_summary "
        "true, also write summary_en (60-100 words) and summary_ja (120-200 Japanese "
        "characters); for the others set both to empty strings. Return exactly one result "
        "per pmid, for every pmid supplied. Return only a JSON object that conforms "
        "exactly to this JSON Schema; do not use Markdown fences:\n"
        + json.dumps(refill_schema(), ensure_ascii=False, separators=(",", ":"))
        + terminology_note(glossary, rows)
        + "\n\nINPUT PAPERS:\n" + json.dumps(payload, ensure_ascii=False)
    )


def claude_prompt(rows, glossary=""):
    payload = []
    for row in rows:
        payload.append({
            "pmid": row["pmid"],
            "title": row["title"] or "",
            "journal": row["journal_abbrev"] or row["journal_title"] or "",
            "year": row["publication_year"],
            "abstract": source_abstract(row),
        })
    return (
        DOMAIN_NOTE + " " + study_design.DESIGN_NOTE + " For each paper below, judge relevance (relevant/uncertain/not_relevant/cns_gct) "
        "with a one-sentence Japanese reason, and write a short bilingual summary: summary_en "
        "60-100 words, summary_ja 120-200 Japanese characters. Also write title_ja: a natural, "
        "faithful Japanese translation of the title (this is displayed as the paper's heading "
        "in Japanese mode, so keep it a title, not a sentence-form summary). Also write "
        "abstract_ja: a full, faithful Japanese translation of the abstract (not a summary -- "
        "translate the whole thing, preserving its structure/sections if it has them), but ONLY "
        "when relevance is relevant or uncertain: "
        "if relevance is not_relevant or cns_gct, set abstract_ja to an empty string and do not "
        "translate it (still write the reasons, summaries and title_ja). For cns_gct only, also "
        "set summary_ja to an empty string (write summary_en and title_ja as usual). If the "
        "abstract is empty, judge relevance and write title_ja from the title alone, and set "
        "summary_en, summary_ja and abstract_ja to empty strings (there is no source text to "
        "summarize or translate; they are filled in separately). Return exactly one result "
        "per pmid, for every pmid supplied. Return only a JSON object that conforms exactly to this JSON "
        "Schema; do not use Markdown fences:\n"
        + json.dumps(claude_schema(), ensure_ascii=False, separators=(",", ":"))
        + terminology_note(glossary, rows)
        + "\n\nINPUT PAPERS:\n" + json.dumps(payload, ensure_ascii=False)
    )


def parse_claude_payload(response):
    structured = response.get("structured_output")
    if isinstance(structured, dict):
        return structured
    result = response.get("result")
    if not isinstance(result, str):
        raise ValueError("Claude Code JSON response did not contain a textual result")
    text = result.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    # raw_decode, not json.loads: the model sometimes appends text (or a second object) after the JSON; the first
    # object is the answer, and failing the whole batch on trailing text just pays for the same call again.
    parsed, _ = json.JSONDecoder().raw_decode(text)
    if not isinstance(parsed, dict):
        raise ValueError("Claude result must be a JSON object")
    return parsed


# Model and effort for every AI batch task (relevance, translation, term extraction, screening).
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_EFFORT = "low"


ALLOW_OTHER_MODEL_ENV = "GCT_ALLOW_OTHER_MODEL"


def require_default_model(model):
    """AI の処理は、既定のモデル(DEFAULT_MODEL)で行う。別のモデルは、比較などの目的で、明示したときだけ使える。
    (2026-12 に、別のモデルで処理した結果が DB に入った事故の再発防止。env GCT_ALLOW_OTHER_MODEL=1 で許可)"""
    if model and model != DEFAULT_MODEL and os.environ.get(ALLOW_OTHER_MODEL_ENV) != "1":
        raise SystemExit(
            f"モデル {model} は使えません。AI の処理は {DEFAULT_MODEL} で行います(別のモデルを試すときだけ、"
            f"環境変数 {ALLOW_OTHER_MODEL_ENV}=1 を付けます。結果を DB に入れる処理では付けないでください)。")


def call_claude(prompt, model="", max_retries=2, effort=""):
    require_default_model(model)
    if shutil.which("claude") is None:
        raise RuntimeError("Claude Code executable was not found. Install/login before using --claude.")
    command = [
        "claude", "-p", "Complete the JSON task supplied on standard input.",
        "--output-format", "json", "--max-turns", "5", "--no-session-persistence",
        # This is a pure text-in/JSON-out task; it should never need a tool. Without this, the
        # child inherits every built-in tool plus whatever MCP servers/CLAUDE.md/settings apply
        # to the caller, and would occasionally try to use one (e.g. Bash, to write its answer to
        # a file instead of returning it) -- get denied (headless -p has no one to approve it),
        # and burn a turn on that instead of ever emitting the final JSON, hitting --max-turns.
        # Disabling tools entirely removes that failure mode at the source.
        "--tools", "", "--strict-mcp-config",
    ]
    if model:
        command.extend(["--model", model])
    if effort:
        command.extend(["--effort", effort])

    # subprocess.run inherits the parent environment by default. When this script itself
    # runs inside an active Claude Code session (e.g. called from a shell tool during an
    # interactive session), CLAUDE_CODE_SESSION_ID/CLAUDE_CODE_CHILD_SESSION are set and get
    # passed straight through, causing the child `claude -p` call to resume that surrounding
    # session (and its whole history/cache) instead of running as an isolated one-shot call --
    # confirmed by the child's reported session_id matching the caller's. That caused
    # intermittent empty-stdout failures and made cost/latency balloon with the caller's
    # growing transcript. Stripping these env vars forces a genuinely fresh session per call.
    child_env = {
        key: value for key, value in os.environ.items()
        if key not in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_REMOTE_SESSION_ID")
    }

    last_error = None
    # Summed over every attempt, not just the one that succeeds: a failed attempt that got as
    # far as a response (e.g. error_max_turns) was still billed, and dropping it would make the
    # cost log under-report exactly the batches that went wrong.
    total_cost = 0.0
    for attempt in range(1, max_retries + 2):
        if attempt > 1:
            time.sleep(RETRY_BACKOFF_SECONDS * 2 ** (attempt - 2))
        completed = subprocess.run(
            command, input=prompt, capture_output=True, text=True, check=False, env=child_env,
        )
        try:
            response = json.loads(completed.stdout)
        except json.JSONDecodeError:
            response = None
        if isinstance(response, dict):
            total_cost += response.get("total_cost_usd") or 0.0
        if completed.returncode:
            last_error = RuntimeError(f"Claude Code failed ({completed.returncode}): {completed.stderr.strip()}")
            print(f"warning: call_claude attempt {attempt} failed to run: {last_error}", file=sys.stderr)
            continue
        try:
            if not isinstance(response, dict):
                raise ValueError("Claude Code stdout was not a JSON object")
            structured = parse_claude_payload(response)
        except ValueError as error:
            # Occasionally the model exhausts --max-turns mid tool-use without ever emitting a
            # final text response (subtype often "error_max_turns"); retrying is usually enough.
            subtype = response.get("subtype") if isinstance(response, dict) else None
            last_error = error
            print(
                f"warning: call_claude attempt {attempt} could not parse a response "
                f"(subtype={subtype}): {error}", file=sys.stderr,
            )
            continue
        result = {}
        for item in structured.get("papers", []):
            # str(): a model that returns pmid as a number would otherwise silently miss every
            # row's lookup in main() after the batch has already been paid for.
            result[str(item.get("pmid", ""))] = item
        return result, total_cost

    raise RuntimeError(
        f"call_claude failed after {max_retries + 1} attempts "
        f"(cost_usd spent on them: {total_cost:.4f}): {last_error}"
    )


def retranslate(args, rows, row_conn, shard_conns, glossary, batch_id):
    counts = {"retranslated": 0, "title_only": 0, "claude_not_run": 0}
    results, cost_usd = ({}, 0.0)
    if args.claude:
        results, cost_usd = call_claude(retranslate_prompt(rows, glossary), args.model, effort=args.effort)
    backup = []
    for row in rows:
        pmid = row["pmid"]
        result = results.get(pmid)
        if result is None:
            counts["claude_not_run"] += 1
            continue  # dry run, or the model skipped this paper: leave the row as it is
        has_abstract = bool(source_abstract(row))
        title_ja = (result.get("title_ja") or "").strip() or row["ai_title_ja"]
        # an empty answer never replaces an existing translation; a no-abstract row keeps its sentinels
        abstract_ja = (result.get("abstract_ja") or "").strip() if has_abstract else row["ai_abstract_ja"]
        summary_ja = (result.get("summary_ja") or "").strip() if has_abstract else row["ai_summary_ja"]
        abstract_ja = abstract_ja or row["ai_abstract_ja"]
        summary_ja = summary_ja or row["ai_summary_ja"]
        backup.append({"pmid": pmid, "batch_id": batch_id, "old": {
            "title_ja": row["ai_title_ja"], "abstract_ja": row["ai_abstract_ja"], "summary_ja": row["ai_summary_ja"]}})
        row_conn[pmid].execute(
            "UPDATE papers SET ai_title_ja = ?, ai_abstract_ja = ?, ai_summary_ja = ?, ai_processed_at = ?, "
            "batch_id = ? WHERE pmid = ?", (title_ja, abstract_ja, summary_ja, now_utc(), batch_id, pmid))
        counts["retranslated" if has_abstract else "title_only"] += 1
    if backup and args.backup:
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        with args.backup.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(item, ensure_ascii=False) + "\n" for item in backup)
    for conn in shard_conns.values():
        conn.commit()
    summary = {"batch_id": batch_id, "batch_size": len(rows), "claude_used": args.claude, **counts,
               "cost_usd": cost_usd, "glossary": glossary_id(glossary)}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("RESULT_JSON:" + json.dumps(summary, ensure_ascii=False))
    if args.cost_log and args.claude:
        _append_cost_log(args.cost_log, batch_id, len(rows), args.model, cost_usd, glossary)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db-dir", type=pathlib.Path, required=True)
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument(
        "--pmids",
        help="Comma-separated PMIDs to process instead of the usual newest-first --batch-size "
             "selection -- e.g. to fix a small, specific set of rows without touching (or paying "
             "for) whatever else is next in the queue. Still respects the mode's usual filter "
             "(relevance_status IS NULL for the normal pass, ='kept' with missing translations "
             "for --refill-missing-translations): a PMID that doesn't match is silently skipped, "
             "same as if it weren't in the queue at all. --batch-size is ignored when this is set.",
    )
    parser.add_argument("--claude", action="store_true", help="Actually call Claude; omit for a structural dry run")
    parser.add_argument(
        "--glossary", type=pathlib.Path,
        help="Japanese terminology glossary embedded in the prompt. Default: <db-dir>/../reference/terminology/"
             "terminology_ja.md in the data repository. A missing file is an error.",
    )
    parser.add_argument("--no-glossary", action="store_true", help="Run without a glossary (explicit opt-out)")
    parser.add_argument(
        "--model", default=DEFAULT_MODEL,
        help="Model for the Claude Code call (default: %(default)s). Escalate a specific batch with "
             "--model sonnet if a digest ever looks off.",
    )
    parser.add_argument(
        "--effort", default=DEFAULT_EFFORT, choices=["low", "medium", "high", "xhigh", "max"],
        help="Effort level passed to claude --effort (default: %(default)s).",
    )
    parser.add_argument(
        "--cost-log", type=pathlib.Path,
        help="Append {batch_id, papers, model, cost_usd} as a JSON line here after each run, "
             "and print the cumulative total across every line in the file. Lets a caller (or a "
             "human) track spend across many invocations without re-deriving it each time.",
    )
    parser.add_argument(
        "--refill-missing-translations", action="store_true",
        help="Instead of pulling pending (relevance_status IS NULL) rows, pulls already-'kept' "
             "rows whose ai_title_ja/ai_abstract_ja are still empty (i.e. processed by an older "
             "batch, before those fields existed) and fills in just those two fields. Relevance, "
             "summaries, and relevance_status are left untouched -- this only backfills "
             "translations, it never re-judges relevance. (Exception: rows with no abstract get "
             "the fixed no-abstract sentinels in abstract_ja and both summaries; see above.)",
    )
    parser.add_argument(
        "--retranslate", action="store_true",
        help="Redo the translations (title_ja, abstract_ja, summary_ja) of already-translated 'kept' papers given by "
             "--pmids, following the glossary. Relevance, English fields and review/publish state are untouched. "
             "Use --backup to save the replaced values (reversible).",
    )
    parser.add_argument("--backup", type=pathlib.Path,
                        help="--retranslate: append the replaced translations to this JSONL file before overwriting")
    args = parser.parse_args()
    if args.retranslate and not args.pmids:
        parser.error("--retranslate needs --pmids")
    glossary = "" if args.no_glossary else load_glossary(args.glossary or default_glossary_path(args.db_dir))
    if glossary:
        print(f"glossary: {glossary_terms(glossary)} terms, id {glossary_id(glossary)}")

    shard_paths = existing_shard_paths(args.db_dir)
    if not shard_paths:
        print("No shard database files found under --db-dir. Nothing to do.")
        return
    shard_conns = {path: connect(path) for path in shard_paths}  # newest era first

    if args.retranslate:
        base_where = "relevance_status = 'kept' AND ai_title_ja IS NOT NULL AND ai_title_ja != ''"
        empty_message = "None of the --pmids is a translated 'kept' paper. Nothing to do."
    elif args.refill_missing_translations:
        base_where = REFILL_WHERE
        empty_message = "No 'kept' papers with a missing translation or summary in any shard. Nothing to do."
    else:
        base_where = "relevance_status IS NULL"
        empty_message = "No pending papers (relevance_status IS NULL) in any shard. Nothing to do."

    pmids = [p.strip() for p in args.pmids.split(",")] if args.pmids else None
    if pmids:
        placeholders = ",".join("?" * len(pmids))
        select_sql = f"SELECT * FROM papers WHERE {base_where} AND pmid IN ({placeholders})"
        select_params = pmids
        empty_message = "None of --pmids matched the mode's filter (already done, wrong status, etc.) in any shard."
    else:
        select_sql = f"SELECT * FROM papers WHERE {base_where} ORDER BY publication_year DESC, pmid DESC LIMIT ?"
        select_params = None  # filled in per-shard below (remaining budget)

    rows = []
    row_conn = {}  # pmid -> connection, for writing results back to the right shard
    for conn in shard_conns.values():
        if pmids:
            params = select_params  # every shard is checked; a pmid only lives in one
        else:
            if len(rows) >= args.batch_size:
                break
            params = (args.batch_size - len(rows),)
        for row in conn.execute(select_sql, params).fetchall():
            rows.append(row)
            row_conn[row["pmid"]] = conn

    if not rows:
        print(empty_message)
        return

    batch_id = now_utc()
    ai_results = {}
    cost_usd = 0.0
    if args.retranslate:
        retranslate(args, rows, row_conn, shard_conns, glossary, batch_id)
        return
    if args.refill_missing_translations:
        # A no-abstract row needs nothing from the AI here unless its title_ja is also missing.
        ai_rows = [row for row in rows if source_abstract(row) or not (row["ai_title_ja"] or "").strip()]
    else:
        ai_rows = rows  # relevance always needs the AI
    if args.claude and ai_rows:
        prompt = (refill_prompt(ai_rows, glossary) if args.refill_missing_translations
                  else claude_prompt(ai_rows, glossary))
        ai_results, cost_usd = call_claude(prompt, args.model, effort=args.effort)

    if args.refill_missing_translations:
        counts = {"filled": 0, "no_abstract": 0, "claude_not_run": 0}
        for row in rows:
            pmid = row["pmid"]
            if not args.claude:
                counts["claude_not_run"] += 1
                continue  # dry run: report only, never write to the shards
            if not source_abstract(row):
                result = ai_results.get(pmid, {})
                title_ja = result.get("title_ja") or row["ai_title_ja"] or ""
                if not title_ja:
                    counts["claude_not_run"] += 1
                    continue
                # Summaries too, not just abstract_ja: a no-abstract row's existing summaries were
                # written by the old prompt from the title alone, which is what this replaces.
                row_conn[pmid].execute(
                    "UPDATE papers SET ai_title_ja = ?, ai_abstract_ja = ?, ai_summary_en = ?, "
                    "ai_summary_ja = ?, ai_processed_at = ?, batch_id = ? WHERE pmid = ?",
                    (title_ja, NO_ABSTRACT_JA, NO_ABSTRACT_SUMMARY_EN, NO_ABSTRACT_JA,
                     now_utc(), batch_id, pmid),
                )
                counts["no_abstract"] += 1
                continue
            result = ai_results.get(pmid)
            if result is None:
                counts["claude_not_run"] += 1
                continue
            row_conn[pmid].execute(
                "UPDATE papers SET ai_title_ja = ?, ai_abstract_ja = ?, "
                # a summary is filled only where it is missing: an existing one is never replaced
                "ai_summary_en = CASE WHEN COALESCE(ai_summary_en, '') = '' THEN ? ELSE ai_summary_en END, "
                "ai_summary_ja = CASE WHEN COALESCE(ai_summary_ja, '') = '' THEN ? ELSE ai_summary_ja END, "
                "ai_processed_at = ?, batch_id = ? WHERE pmid = ?",
                (result.get("title_ja", ""), result.get("abstract_ja", ""),
                 result.get("summary_en", ""), result.get("summary_ja", ""), now_utc(), batch_id, pmid),
            )
            counts["filled"] += 1

        for conn in shard_conns.values():
            conn.commit()

        still_missing = sum(
            conn.execute(f"SELECT COUNT(*) FROM papers WHERE {REFILL_WHERE}").fetchone()[0]
            for conn in shard_conns.values()
        )
        summary = {
            "batch_id": batch_id, "batch_size": len(rows), "claude_used": args.claude, **counts,
            "still_missing": still_missing, "cost_usd": cost_usd, "glossary": glossary_id(glossary),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("RESULT_JSON:" + json.dumps(summary, ensure_ascii=False))
        if args.cost_log and args.claude:
            _append_cost_log(args.cost_log, batch_id, len(rows), args.model, cost_usd, glossary)
        return

    counts = {"relevant": 0, "uncertain": 0, "not_relevant": 0, "cns_gct": 0, "no_abstract": 0, "claude_not_run": 0}
    digest = []
    for row in rows:
        pmid = row["pmid"]
        result = ai_results.get(pmid)
        # 研究デザイン(タグ): 出版タイプで確実に決まるものはそれ、決まらないものや症例報告・総説は AI の判定
        tags = study_design.final_design(classify(json_load(row["publication_types"])),
                                         (result or {}).get("study_design"))
        if result is None:
            counts["claude_not_run"] += 1
            if not args.claude:
                continue  # dry run: report only, never write to the shards
            relevance = ""
            reason = "claude_result_missing"
            summary_en = summary_ja = title_ja = abstract_ja = ""
        else:
            relevance = result.get("relevance", "")
            reason = result.get("relevance_reason", "")
            summary_en = result.get("summary_en", "")
            summary_ja = result.get("summary_ja", "")
            title_ja = result.get("title_ja", "")
            abstract_ja = result.get("abstract_ja", "")
            if relevance == "cns_gct":
                summary_ja = ""  # English summary only: saves output tokens for papers that are out of scope
            if relevance in ("not_relevant", "cns_gct"):
                abstract_ja = ""  # not translated (see the module docstring), whatever the model returned
            counts[relevance] = counts.get(relevance, 0) + 1
            if not source_abstract(row):
                # Set here regardless of what the model returned: the prompt asks for empty
                # strings, but nothing it could put in these fields would be grounded in source text.
                summary_en, summary_ja, abstract_ja = NO_ABSTRACT_SUMMARY_EN, NO_ABSTRACT_JA, NO_ABSTRACT_JA
                counts["no_abstract"] += 1

        status = DEFAULT_STATUS.get(relevance)  # None (still pending) if claude wasn't run
        row_conn[pmid].execute(
            """UPDATE papers SET
                 ai_relevance = ?, ai_relevance_reason = ?, ai_tags = ?,
                 ai_summary_en = ?, ai_summary_ja = ?, ai_title_ja = ?, ai_abstract_ja = ?,
                 ai_processed_at = ?, batch_id = ?,
                 relevance_status = COALESCE(?, relevance_status),
                 relevance_reviewed_at = CASE WHEN ? IS NOT NULL THEN ? ELSE relevance_reviewed_at END,
                 relevance_note = COALESCE(?, relevance_note)
               WHERE pmid = ?""",
            (relevance, reason, json.dumps([tags] if tags else [], ensure_ascii=False),
             summary_en, summary_ja, title_ja, abstract_ja, now_utc(), batch_id,
             status, status, now_utc(), CNS_NOTE if relevance == "cns_gct" else None, pmid),
        )
        if relevance in ("uncertain", "not_relevant", "cns_gct"):
            digest.append((pmid, row["publication_year"], row["title"], relevance, reason))

    for conn in shard_conns.values():
        conn.commit()

    still_pending = sum(
        conn.execute("SELECT COUNT(*) FROM papers WHERE relevance_status IS NULL").fetchone()[0]
        for conn in shard_conns.values()
    )
    summary = {
        "batch_id": batch_id, "batch_size": len(rows), "claude_used": args.claude, **counts,
        "still_pending": still_pending, "cost_usd": cost_usd, "glossary": glossary_id(glossary),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # Also on a single sentinel-prefixed line, since retry warnings or the digest below can put
    # other text before/after the pretty-printed block above in a combined stdout+stderr capture,
    # breaking naive "parse from the start" extraction. Callers should grep for this line.
    print("RESULT_JSON:" + json.dumps(summary, ensure_ascii=False))

    if args.cost_log and args.claude:
        _append_cost_log(args.cost_log, batch_id, len(rows), args.model, cost_usd, glossary)

    if digest:
        print("\n--- uncertain / not_relevant this batch (skim and correct if needed) ---")
        for pmid, year, title, relevance, reason in digest:
            print(f"[{relevance:12s}] ({year}) {title[:80]}\n              -> {reason}")


if __name__ == "__main__":
    main()
