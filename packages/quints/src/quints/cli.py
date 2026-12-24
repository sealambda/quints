"""`quints` — Swiss VAT & accounting CLI for plain-text (beancount) books."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC
from datetime import date as Date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import typer
from beancount.core import prices as bc_prices
from pydantic import ValidationError
from typer.core import TyperGroup

from beangulp_stripe import StripeError

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from .invoice.bank import Check as BankCheck
    from .invoice.model import Invoice, Issuer, Totals
    from .invoice.reference import PaymentReference
    from .invoice.verify import CrossCheck

from . import (
    closing as closing_mod,
)
from . import (
    config as config_mod,
)
from . import (
    diagnostics,
    ledger,
    ui,
)
from . import (
    ech0217 as ech0217_mod,
)
from . import (
    fx as fx_mod,
)
from . import (
    importing as importing_mod,
)
from . import (
    inbox as inbox_mod,
)
from . import (
    init as init_mod,
)
from . import (
    kmu as kmu_mod,
)
from . import (
    liability as liability_mod,
)
from . import (
    match as match_mod,
)
from . import (
    mwst as mwst_mod,
)
from . import (
    payables as pay_mod,
)
from . import (
    prices as prices_mod,
)
from . import (
    receivables as recv_mod,
)
from . import (
    settlement as settle_mod,
)
from . import (
    vat as vat_mod,
)


def _fail(message: str) -> NoReturn:
    """The one way this CLI reports a problem: `ERROR: …` on stderr, exit 1."""
    typer.secho(f"ERROR: {message}", fg="red", err=True)
    raise typer.Exit(1)


# Segments pydantic adds to a location to say *which arm of a union* failed —
# `customer.str`, `customer.function-after[_vat_id_checksum(), Party]`. They
# name the schema, not a key in anyone's YAML, so they are dropped.
_UNION_ARM = re.compile(r"\[.*\]$")
_SCALAR_ARMS = frozenset({"str", "int", "float", "bool", "dict", "list", "none"})


def _field_path(loc: tuple[int | str, ...]) -> str:
    """The dotted path as it appears in the user's file, union tags removed."""
    parts: list[str] = []
    for segment in loc:
        text = str(segment)
        if _UNION_ARM.search(text) or (parts and text in _SCALAR_ARMS):
            continue
        parts.append(text)
    return ".".join(parts)


def _authoring_problems(exc: ValidationError) -> str:
    """Pydantic's field errors as `bank.EUR.iban — what is wrong`.

    Pydantic's own rendering leads with an internal model name and trails each
    entry with `[type=…, input_value=…]` and a docs URL — noise for someone who
    only wants to know which key in their YAML to fix.
    """
    problems: list[str] = []
    for e in exc.errors():
        # A whole-model validator (a VAT-ID checksum, say) has an empty loc —
        # there is no field to name, so the sentence stands on its own.
        field = _field_path(e["loc"])
        message = e["msg"].removeprefix("Value error, ")
        problem = f"{field} — {message}" if field else message
        if problem not in problems:  # union arms can repeat one complaint
            problems.append(problem)
    if len(problems) == 1:
        return f"{exc.title}: {problems[0]}"
    return "\n".join([f"{len(problems)} problems in {exc.title}:", *(f"  {p}" for p in problems)])


class _FileErrors(ValueError):
    """The errors of several authoring files, so none hides behind another."""

    def __init__(self, errors: list[ValueError]) -> None:
        self.errors = errors
        super().__init__(
            "\n".join(
                _authoring_problems(e) if isinstance(e, ValidationError) else str(e) for e in errors
            )
        )


def _error_items(exc: ValueError) -> list[dict[str, str | None]]:
    """An error as `--json` reports it: `{code, field, message}` per problem.

    `code` is stable: pydantic's error type for a field of an authoring file
    (`file` names which), the check's name for a `Problems` entry, else
    `error`."""
    from .invoice.model import Problems

    if isinstance(exc, _FileErrors):
        return [item for e in exc.errors for item in _error_items(e)]
    if isinstance(exc, ValidationError):
        return [
            {
                "code": e["type"],
                "file": exc.title,
                "field": _field_path(e["loc"]) or None,
                "message": e["msg"].removeprefix("Value error, "),
            }
            for e in exc.errors()
        ]
    if isinstance(exc, Problems):
        return [{"code": p.code, "field": p.field, "message": p.message} for p in exc.problems]
    return [{"code": "error", "field": None, "message": str(exc)}]


class _CleanErrors(TyperGroup):
    """Report a domain error as one `ERROR:` line instead of a traceback.

    The domain modules raise `ValueError` for everything a user can get wrong —
    an unbalanced invoice, a missing BIC, a malformed IBAN (pydantic's
    `ValidationError` is one too). Those are not crashes, and a Python
    traceback buries the sentence that says what to fix. Catching here covers
    every command and sub-group: click invokes the whole chain inside this
    call. Set `QUINTS_TRACEBACK=1` to get the traceback back when the error
    turns out to be a bug in quints rather than in the books.
    """

    # `ctx` is deliberately untyped: typer vendors its own click fork, so the
    # only name for the real type is `typer._click.core.Context` — private, and
    # a different class from `click.Context`. We never touch the context here.
    def invoke(self, ctx: Any) -> object:
        # Read before click consumes them: under --json the error is JSON too.
        as_json = "--json" in [*ctx._protected_args, *ctx.args]  # pyright: ignore[reportPrivateUsage]
        try:
            return super().invoke(ctx)
        except ValueError as exc:
            if os.environ.get("QUINTS_TRACEBACK"):
                raise
            if as_json:
                _json_out({"ok": False, "errors": _error_items(exc)})
                raise typer.Exit(1) from None
            _fail(_authoring_problems(exc) if isinstance(exc, ValidationError) else str(exc))


app = typer.Typer(
    cls=_CleanErrors,
    no_args_is_help=True,
    add_completion=True,
    help="quints — Swiss VAT & accounting for plain-text books (VAT, statements, imports).",
)

# --help panels, in display order (a panel appears where its first command is
# registered, so registration order below is deliberate).
PANEL_START = "Getting started"
PANEL_VAT = "VAT"
PANEL_INVOICING = "Invoicing & open items"  # invoicing, receivables, payables
PANEL_BANK = "Banking & reconciliation"
PANEL_REPORTS = "Reports & year-end"
PANEL_RATES = "Rates & FX"


def _print_version(value: bool) -> None:
    if value:
        from . import __version__

        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def root(
    config: Path | None = typer.Option(
        None,
        "--config",
        help="quints.toml path (default: the one beside the ledger or above it, "
        "else ./quints.toml, else built-in defaults).",
    ),
    version: bool = typer.Option(
        False,
        "--version",
        help="Print the quints version and exit.",
        callback=_print_version,
        is_eager=True,
    ),
):
    config_mod.set_path(config)
    config_mod.use_ledger(None)  # a command that reads a ledger names it


def _lang_option() -> str:
    return typer.Option(
        None,
        "--lang",
        "-l",
        help="Report language: en, de, fr or it (default from quints.toml).",
    )


def _report_lang(lang: str | None) -> str:
    """--lang, else `[report] language`: refused unless quints prints in it."""
    lang = lang or config_mod.get().report_language
    if lang not in config_mod.REPORT_LANGUAGES:
        _fail(
            f"report language {lang!r}: quints prints reports in "
            f"{', '.join(config_mod.REPORT_LANGUAGES)}"
        )
    return lang


def _emit(
    report: DataclassInstance, render: Callable[..., object], lang: str | None, as_json: bool
) -> None:
    if as_json:
        import dataclasses
        import json

        typer.echo(json.dumps(dataclasses.asdict(report), indent=2, default=str))
    else:
        render(report, lang=_report_lang(lang))


def _file_option() -> Path:
    return typer.Option(ledger.DEFAULT_LEDGER, "--file", "-f", help="Ledger file.")


def _parse_date(text: str) -> Date:
    try:
        return Date.fromisoformat(text)
    except ValueError:
        typer.secho(f"ERROR: invalid date {text!r} (use YYYY-MM-DD)", fg="red", err=True)
        raise typer.Exit(1) from None


def _json_out(payload: object) -> None:
    """Emit a machine-readable payload (Decimals/dates as strings)."""
    import json

    typer.echo(json.dumps(payload, indent=2, default=str))


def _relative(path: Path) -> str:
    """``inbox/2026-05-15.acme.INV-1.pdf`` rather than an absolute path."""
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _problems(violations: list[ledger.Violation], *, err: bool = False) -> None:
    """List what a command found wrong in the books (loader errors and the like).

    ``err``: on stderr, for commands whose stdout is text to paste.
    """
    if violations:
        console = ui.err_console if err else ui.console
        console.print(ui.violations_table(violations, "Problems in the books"))


def _chf_rate(file: Path, inv: Invoice) -> Decimal | None:
    """CHF per unit of a foreign invoice's currency on its issue date, for the
    ledger draft's VAT — None when it is CHF already, a pro forma (owed at the
    day received), or the books hold no rate (the draft says so)."""
    if inv.currency == "CHF" or inv.proforma:
        return None
    entries, _ = ledger.load_entries(file)  # its errors were listed by the cross-check
    _, rate = ledger.rate(bc_prices.build_price_map(entries), inv.currency, inv.issue_date)
    return rate


def _require_ledger(file: Path) -> None:
    config_mod.use_ledger(file)
    if not file.exists():
        typer.secho(f"ERROR: ledger not found: {file}", fg="red", err=True)
        raise typer.Exit(1)


def _period(from_: str | None, to: str | None, year: int | None) -> tuple[str, str]:
    if year is not None:
        return f"{year}-01-01", f"{year}-12-31"
    if from_ and to:
        return _parse_date(from_).isoformat(), _parse_date(to).isoformat()
    typer.secho("ERROR: provide --year, or both --from and --to.", fg="red", err=True)
    raise typer.Exit(1)


def _vat_period(
    period: str | None, from_: str | None, to: str | None
) -> tuple[str, str, str | None]:
    """Resolve --period / --from/--to into (date_from, date_to, label).

    A period is a quarter (``2026-Q2``, the effective method's Abrechnungs-
    periode), a half-year (``2026-H1``, the Saldosteuersatz method's) or a
    bare year (``2026``, the annual settlement).
    """
    if period:
        try:
            date_from, date_to = mwst_mod.period_range(period)
            label = mwst_mod.period_label(period)
        except ValueError as e:
            typer.secho(f"ERROR: {e}", fg="red", err=True)
            raise typer.Exit(1) from None
        return date_from, date_to, label
    if from_ and to:
        return _parse_date(from_).isoformat(), _parse_date(to).isoformat(), None
    typer.secho("ERROR: provide --period, or both --from and --to.", fg="red", err=True)
    raise typer.Exit(1)


_PERIOD_HELP = "e.g. 2026-Q2, 2026-H1 or 2026 (instead of --from/--to)."


# ── getting started ───────────────────────────────────────────────────────────


@app.command(rich_help_panel=PANEL_START)
# p10: allow R4 -- 45 of its lines are the typer option signature; the body delegates
def init(
    directory: Path = typer.Argument(
        Path("."), help="Target project directory (created if missing)."
    ),
    name: str | None = typer.Option(None, "--name", help="Entity name, e.g. 'Acme GmbH'."),
    legal_form: str | None = typer.Option(
        None,
        "--legal-form",
        help="Legal form: gmbh, ag, or einzelfirma (sole proprietorship / freelancer).",
    ),
    lang: str | None = typer.Option(
        None, "--lang", "-l", help="Report language: en, de, fr or it."
    ),
    vat_since: str | None = typer.Option(
        None,
        "--vat-registered-since",
        metavar="YYYY-MM-DD|no",
        help="The day VAT liability started, or 'no' for a business below the "
        "CHF 100'000 threshold (Art. 10 MWSTG) — no VAT on invoices, nothing to file.",
    ),
    vat_method: str | None = typer.Option(
        None, "--vat-method", help="effective (default) or saldo (Saldosteuersatz, Art. 37 MWSTG)."
    ),
    saldo_rates: str | None = typer.Option(
        None,
        "--saldo-rate",
        help="Comma-separated Saldosteuersätze the ESTV granted, in per cent (e.g. 6.2,1.3). "
        "Permitted values are law — Verordnung der ESTV, SR 641.202.62.",
    ),
    importers: str | None = typer.Option(
        None, "--importers", help="Comma-separated: ubs, yapeal, wise, stripe (default: none)."
    ),
    samples: bool = typer.Option(
        False, "--samples", help="Include a demo quarter of transactions."
    ),
    ci: str | None = typer.Option(
        None, "--ci", help="CI to set up: github (default), gitlab or none."
    ),
    answers_file: Path | None = typer.Option(
        None, "--answers", help="TOML answer-file for non-interactive scaffolding."
    ),
    use_git: bool = typer.Option(
        True,
        "--git/--no-git",
        help="git init + commit the pristine scaffold (skipped inside an existing repo).",
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite existing files."),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Skip prompts; unanswered questions get demo defaults (not for real books).",
    ),
    questions: bool = typer.Option(
        False,
        "--questions",
        help="List what init asks and where each answer is found, then exit. "
        "For agents and scripts: answer with the flags, ask a human the rest.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
):
    """Scaffold a new quints project (chart of accounts, per-year books,
    quints.toml, pyproject.toml, AGENTS.md).

    Deterministic: the same answers always produce the same files. Run
    interactively, pass every answer as a flag (--questions lists them), or
    feed a TOML answer-file with --answers for CI/repeatable setups."""
    if questions:
        _report_questions(as_json)
        return
    answers = _init_answers_file(answers_file)
    interactive = answers_file is None and not yes
    try:
        answers = _init_identity(answers, interactive, answers_file is None, legal_form, name, lang)
        answers = _init_vat(answers, interactive, vat_since, vat_method, saldo_rates)
    except typer.Abort:
        # A prompt with nobody to answer it: an agent, a script, CI.
        typer.secho(
            "ERROR: a question was left unanswered and nothing was written. Not at a "
            "terminal? Pass each answer as a flag: `quints init --questions` lists them.",
            fg="red",
            err=True,
        )
        raise typer.Exit(1) from None
    if importers is not None:
        answers = replace(
            answers, importers=tuple(i.strip() for i in importers.split(",") if i.strip())
        )
    if samples:
        answers = replace(answers, include_samples=True)
    if ci is not None:
        answers = replace(answers, ci=ci.strip().lower())

    try:
        files = init_mod.plan(answers)
    except init_mod.InitError as e:
        typer.secho(f"ERROR: {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    result = init_mod.write(directory, files, force=force)
    git_result = (
        init_mod.init_git(directory, result.written) if use_git and result.written else None
    )
    _report_init(directory, answers, result, git_result, as_json)


_QUESTION = {q.key: q for q in init_mod.QUESTIONS}


def _report_questions(as_json: bool) -> None:
    """The questionnaire itself: what to answer, and where each answer is found."""
    if as_json:
        import dataclasses

        _json_out({"questions": [dataclasses.asdict(q) for q in init_mod.QUESTIONS]})
        return
    for q in init_mod.QUESTIONS:
        ui.console.print(f"[b]{q.flag}[/]  {q.prompt}", highlight=False)
        if q.asked_if:
            ui.console.print(f"  only if: {q.asked_if}", highlight=False)
        ui.console.print(f"  {q.source}\n", highlight=False)


def _init_answers_file(answers_file: Path | None) -> init_mod.Answers:
    """The answer-file's answers, or the defaults when there is none."""
    if answers_file is None:
        return init_mod.Answers()
    if answers_file.is_dir():
        typer.secho(f"ERROR: answer-file is a directory: {answers_file}", fg="red", err=True)
        raise typer.Exit(1)
    if not answers_file.exists():
        typer.secho(f"ERROR: answer-file not found: {answers_file}", fg="red", err=True)
        raise typer.Exit(1)
    try:
        return init_mod.load_answers(answers_file)
    except OSError as e:
        typer.secho(
            f"ERROR: answer-file cannot be read: {answers_file} ({e.strerror or e})",
            fg="red",
            err=True,
        )
        raise typer.Exit(1) from None


def _init_identity(
    answers: init_mod.Answers,
    interactive: bool,
    no_file: bool,
    legal_form: str | None,
    name: str | None,
    lang: str | None,
) -> init_mod.Answers:
    """Legal form, entity name and report language: flag, else prompt, else as is."""
    if legal_form is not None:
        answers = replace(answers, legal_form=legal_form.strip().lower())
    elif interactive:
        answers = replace(
            answers,
            legal_form=typer.prompt(_QUESTION["legal_form"].prompt, default=answers.legal_form)
            .strip()
            .lower(),
        )
    # An answer-file's entity name is authoritative; otherwise suggest one
    # that matches the chosen legal form instead of the GmbH default.
    example_names = {"gmbh": "Example GmbH", "ag": "Example AG", "einzelfirma": "Jane Doe"}
    if no_file and answers.entity_name == init_mod.Answers.entity_name:
        answers = replace(
            answers, entity_name=example_names.get(answers.legal_form, answers.entity_name)
        )
    if name is not None:
        answers = replace(answers, entity_name=name)
    elif interactive:
        answers = replace(
            answers,
            entity_name=typer.prompt(_QUESTION["entity_name"].prompt, default=answers.entity_name),
        )
    if lang is not None:
        answers = replace(answers, report_language=lang)
    elif interactive:
        answers = replace(
            answers,
            report_language=typer.prompt(
                _QUESTION["report_language"].prompt, default=answers.report_language
            ),
        )
    return answers


def _init_vat(
    answers: init_mod.Answers,
    interactive: bool,
    vat_since: str | None,
    vat_method: str | None,
    saldo_rates: str | None,
) -> init_mod.Answers:
    """VAT registration, method and Saldosteuersätze: flag, else prompt, else as is."""
    # Naming a method answers the question: a VAT method implies registration.
    if vat_since is None and vat_method is None and interactive:
        default = answers.vat_registered_since if answers.vat_registered else None
        vat_since = typer.prompt(
            _QUESTION["vat_registered_since"].prompt,
            default=str(default) if default else "no",
        )
    if vat_since is not None:
        if vat_since.strip().lower() in ("no", "none", "false"):
            answers = replace(answers, vat_registered=False, vat_registered_since=None)
        else:
            answers = replace(
                answers, vat_registered=True, vat_registered_since=_parse_date(vat_since.strip())
            )
    if vat_method is not None:
        answers = replace(answers, vat_method=vat_method.strip().lower())
    elif interactive and answers.vat_registered:
        answers = replace(
            answers,
            vat_method=typer.prompt(_QUESTION["vat_method"].prompt, default=answers.vat_method)
            .strip()
            .lower(),
        )
    if saldo_rates is not None:
        answers = replace(
            answers, saldo_rates=tuple(r.strip() for r in saldo_rates.split(",") if r.strip())
        )
    elif interactive and answers.vat_method == "saldo" and not answers.saldo_rates:
        answers = replace(
            answers,
            saldo_rates=tuple(
                r.strip()
                for r in typer.prompt(_QUESTION["saldo_rates"].prompt).split(",")
                if r.strip()
            ),
        )
    return answers


def _report_init(
    directory: Path,
    answers: init_mod.Answers,
    result: init_mod.WriteResult,
    git_result: init_mod.GitResult | None,
    as_json: bool,
) -> None:
    """What `quints init` wrote, and what to run next."""
    if as_json:
        import dataclasses

        _json_out(
            {
                "directory": str(directory),
                "entity": answers.entity_name,
                "answers": dataclasses.asdict(answers),
                "written": [str(p) for p in result.written],
                "skipped": [str(p) for p in result.skipped],
                "git": dataclasses.asdict(git_result) if git_result else None,
            }
        )
        return
    for path in result.written:
        ui.console.print(f"[ok]created[/] {path}")
    for path in result.skipped:
        ui.console.print(f"[warn]exists, skipped[/] {path} (use --force to overwrite)")
    if git_result:
        if git_result.committed:
            ui.console.print("[ok]git[/] initialised repository, committed the scaffold")
        else:
            ui.console.print(f"[warn]git[/] {git_result.detail}")
    if result.written and not result.skipped:
        ui.console.print(
            f"\nScaffolded [b]{answers.entity_name}[/] in {directory}. "
            "Next: [b]uv sync[/], then [b]quints check[/] and "
            + (
                "[b]quints vat report -p 2026-Q3[/]."
                if answers.vat_registered
                else "[b]quints vat liability[/]."
            )
        )


def _output_format() -> diagnostics.OutputFormat:
    return typer.Option(
        diagnostics.OutputFormat.text,
        "--output-format",
        envvar="QUINTS_OUTPUT_FORMAT",
        case_sensitive=False,
        help="text, json, or a CI runner's own: github, gitlab, azure, sarif.",
    )


def _output_file() -> Path | None:
    return typer.Option(
        None, "--output-file", help="Write the report here instead of stdout (CI artifacts)."
    )


def _write_out(text: str, output_file: Path | None) -> None:
    if output_file is None:
        typer.echo(text, nl=False)
    else:
        ledger.atomic_write(output_file, text)


def _runner_report(
    fmt: diagnostics.OutputFormat,
    found: list[ledger.Violation],
    file: Path,
    title: str,
    summary: str,
    output_file: Path | None,
) -> None:
    """The diagnostics as a CI runner reads them: github, gitlab, azure or sarif."""
    from . import __version__

    if fmt == "github":
        text = diagnostics.github(found, summary)
        if found and (step := os.environ.get("GITHUB_STEP_SUMMARY")):
            with Path(step).open("a", encoding="utf-8") as f:
                f.write(diagnostics.github_summary(found, title))
    elif fmt == "gitlab":
        text = diagnostics.gitlab(found, diagnostics.relative(os.path.abspath(file)))
    elif fmt == "azure":
        text = diagnostics.azure(found)
    else:
        text = diagnostics.sarif(found, __version__)
    _write_out(text, output_file)


@app.command(rich_help_panel=PANEL_START)
def check(
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Also show a per-directive-type breakdown."
    ),
    as_json: bool = typer.Option(False, "--json", help="Alias for --output-format json."),
    output_format: diagnostics.OutputFormat = _output_format(),
    output_file: Path | None = _output_file(),
    strict: bool = typer.Option(False, "--strict", help="Warnings fail the check too."),
    fix: bool = typer.Option(
        False, "--fix", help="Apply the fixes that need no judgement, then check again."
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="Also warn about what is still to review: `!` flags, entries with "
        "no document, bank balances not asserted for a quarter.",
    ),
    base_ref: str | None = typer.Option(
        None,
        "--base-ref",
        metavar="REF",
        help="Report only the problems the books at this revision don't have.",
    ),
    file: Path = _file_option(),
):
    """Validate the ledger, its statements and its open VAT returns; summarize it.

    Beyond bean-check: codes in no statutory row, amounts with no rate, a gap
    between the two statements, the VAT returns not settled yet, and issued
    invoices. Exits 1 on an error, or on a warning with --strict. Each problem
    points at its file and line, in the format a CI runner reads
    (--output-format). `quints explain CODE` says what a code means.
    """
    import dataclasses
    import json

    from beancount.parser import printer

    _require_ledger(file)
    from . import audit, changes

    fmt = diagnostics.OutputFormat.json if as_json else output_format
    cfg = config_mod.get()

    def run(path: Path) -> tuple[ledger.Loaded, list[Any], list[ledger.Violation]]:
        entries, errors = ledger.load_entries(path)
        loaded = (entries, ledger.violations(errors))
        found = audit.audit(path, cfg, loaded=loaded)
        if review:
            found += closing_mod.review(path, entries, cfg)
        return loaded, errors, found

    (entries, loaded), errors, found = run(file)
    fixed = audit.apply_fixes(file, found) if fix else 0
    if fixed:
        (entries, loaded), errors, found = run(file)
    if base_ref is not None:
        with changes.at_ref(file, base_ref) as base_path:
            found = audit.new_since(found, run(base_path)[2] if base_path.exists() else [])
    stats = ledger.stats(entries)
    errs = [d for d in found if d.severity == "error"]
    failed = bool(errs) or (strict and len(found) > len(errs))
    span = (
        f", {stats.first_transaction}..{stats.last_transaction}" if stats.first_transaction else ""
    )
    ok_line = (
        f"OK — no {f'new problems since {base_ref}' if base_ref else 'errors'}. "
        f"{stats.transactions} transaction(s) "
        f"across {stats.directives} directive(s){span}."
    )
    if fmt == "json":
        payload = {
            "ok": not failed,
            "errors": [diagnostics.as_dict(d) for d in errs],
            "warnings": [diagnostics.as_dict(d) for d in found if d.severity == "warning"],
            "fixed": fixed,
            "stats": dataclasses.asdict(stats),
        }
        _write_out(json.dumps(payload, indent=2, default=str) + "\n", output_file)
        raise typer.Exit(int(failed))
    summary = f"quints check failed: {diagnostics.counts(found)}." if failed else ok_line
    if fmt != "text":
        _runner_report(fmt, found, file, "quints check", summary, output_file)
        raise typer.Exit(int(failed))
    # A loader error keeps beancount's view of the entry under it.
    context = {
        (d.file, d.line, d.message): printer.format_error(e).split("\n", 1)[1]
        for d, e in zip(loaded, errors, strict=True)
    }
    lines = [diagnostics.text_line(d) + context.get((d.file, d.line, d.message), "") for d in found]
    if output_file is not None:
        ledger.atomic_write(output_file, "".join(f"{line}\n" for line in lines))
    for d, line in zip(found, lines, strict=True):
        if output_file is None:
            typer.secho(line, fg="red" if d.severity == "error" else "yellow", err=True)
    if fixed:
        typer.secho(f"Fixed {fixed} problem(s).", err=True)
    if failed:
        typer.secho(f"{diagnostics.counts(found)}.", fg="red", err=True)
        raise typer.Exit(1)
    typer.secho(ok_line, fg="green")
    if verbose:
        from rich import box
        from rich.table import Table

        t = Table(box=box.SIMPLE_HEAVY, pad_edge=False)
        t.add_column("Directive")
        t.add_column("Count", justify="right")
        for kind, count in sorted(stats.by_type.items(), key=lambda kv: (-kv[1], kv[0])):
            t.add_row(kind, str(count))
        ui.console.print(t)
        ui.console.print(
            f"[muted]{stats.open_accounts} open account(s) · "
            f"currencies: {', '.join(stats.currencies) or '—'}[/]"
        )


@app.command(rich_help_panel=PANEL_START)
def explain(
    code: str | None = typer.Argument(None, help="A diagnostic's code, e.g. vat-mismatch."),
):
    """What a problem's code means and how to fix it; no code lists them all.

    The diagnostics reference, read from the installed package: no network.
    """
    known = diagnostics.explanations()
    if code is None:
        for name, text in known.items():
            typer.echo(f"{name}: {text.split()[0].strip('.,').lower()}")  # Error. / Warning,
    elif code in known:
        typer.echo(f"{code}\n\n{known[code]}")
    else:
        import difflib

        close = difflib.get_close_matches(code, list(known), n=1)
        _fail(f"unknown code {code!r}" + (f" — did you mean {close[0]}?" if close else ""))


@app.command(rich_help_panel=PANEL_START)
def lsp(file: Path = _file_option()):
    """Serve the problems `quints check` finds to an editor (LSP, over stdio).

    Diagnostics refresh when a file is saved. Needs the extra: quints[lsp].
    """
    _require_ledger(file)
    try:
        from . import lsp as lsp_mod
    except ModuleNotFoundError:
        _fail("`quints lsp` needs pygls: install quints[lsp]")
    lsp_mod.serve(file)


class _ReportFormat(StrEnum):
    text = "text"
    markdown = "markdown"
    json = "json"


def _report_format() -> _ReportFormat:
    # No QUINTS_OUTPUT_FORMAT here: a job that sets it to github runs these too.
    return typer.Option(
        _ReportFormat.text, "--output-format", case_sensitive=False, help="text, markdown or json."
    )


@app.command("diff", rich_help_panel=PANEL_REPORTS)
def diff_cmd(
    base: Path | None = typer.Option(None, "--base", help="The base ledger's main file."),
    base_ref: str | None = typer.Option(
        None, "--base-ref", metavar="REF", help="The ledger as it is at this git revision."
    ),
    at: str | None = typer.Option(
        None, "--at", metavar="YYYY-MM-DD", help="Date of the figures (default: today)."
    ),
    output_format: _ReportFormat = _report_format(),
    file: Path = _file_option(),
):
    """What a change does to the books: transactions added or removed, and how
    the result, EBIT, total assets and the current VAT period move.

    `--output-format markdown` is a ready-made pull-request comment. A base
    that is missing counts as empty books: the change may be the fix.
    """
    import dataclasses

    from . import changes

    if (base is None) == (base_ref is None):
        _fail("give one of --base PATH or --base-ref REF")
    _require_ledger(file)
    on = _parse_date(at) if at else Date.today()

    def report(base_path: Path) -> None:
        d = changes.compute(file, base_path, on)
        if output_format == "json":
            _json_out(dataclasses.asdict(d))
        else:
            typer.echo(changes.render(d, markdown=output_format == "markdown"), nl=False)

    if base_ref is not None:
        with changes.at_ref(file, base_ref) as base_path:
            report(base_path)
    elif base is not None:
        report(base)


@app.command(rich_help_panel=PANEL_REPORTS)
def digest(
    today: str | None = typer.Option(
        None, "--today", metavar="YYYY-MM-DD", help="The day to report as of (default: today)."
    ),
    output_format: _ReportFormat = _report_format(),
    file: Path = _file_option(),
):
    """The state of the books on one page: VAT to settle or pay, open invoices,
    the inbox, and undocumented or unfiled documents. Advisory: always exits 0.
    """
    import dataclasses

    from . import digest as digest_mod

    _require_ledger(file)
    d = digest_mod.compute(file, _parse_date(today) if today else Date.today())
    if output_format == "json":
        _json_out(dataclasses.asdict(d))
    else:
        typer.echo(digest_mod.render(d, markdown=output_format == "markdown"), nl=False)


skills_app = typer.Typer(
    no_args_is_help=True,
    help="Skills for AI agents, in the books' .agents/skills/ and .claude/skills/.",
)
app.add_typer(skills_app, name="skills", rich_help_panel=PANEL_START)


@skills_app.command("install")
def skills_install(
    directory: Path = typer.Argument(Path("."), help="The books' directory (holds quints.toml)."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
):
    """Write this version's agent skills into the books, replacing older copies.

    `quints init` scaffolds them; run this after upgrading quints. Edits to
    those files are overwritten: `git diff` shows what changed."""
    if not (directory / "quints.toml").is_file():
        _fail(f"no quints.toml in {directory}: run this in books made by `quints init`")
    result = init_mod.write(directory, init_mod.skill_files(), force=True)
    if as_json:
        _json_out({"written": [str(p) for p in result.written]})
        return
    for path in result.written:
        ui.console.print(f"[ok]wrote[/] {path}")


# ── VAT ───────────────────────────────────────────────────────────────────────

vat_app = typer.Typer(
    no_args_is_help=True,
    help="VAT, end to end: check whether you must register, report a period, export it "
    "for filing, settle it, "
    "track what's owed, convert foreign amounts. Swiss MWST — effective and "
    "Saldosteuersatz methods, with registration and method changes over time.",
)
app.add_typer(vat_app, name="vat", rich_help_panel=PANEL_VAT)


@vat_app.command("liability")
def vat_liability(
    at: str | None = typer.Option(
        None,
        "--at",
        metavar="YYYY-MM-DD",
        help="Assess as of this day (default: today). Use YYYY-12-31 for a closed year.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Must you be VAT-registered? Turnover per year against the CHF 100'000 threshold.

    Counts the turnover that counts (worldwide, net of VAT, without supplies
    exempt under Art. 21 MWSTG), converts a partial first year to a full one,
    and says whether registration is due and by when — or, once registered,
    whether you may deregister.
    """
    from datetime import datetime

    _require_ledger(file)
    on = _parse_date(at) if at else datetime.now(UTC).date()
    result = liability_mod.compute(file, on)
    if as_json:
        import dataclasses

        _json_out(dataclasses.asdict(result))
        return
    liability_mod.render(result)


@vat_app.command("report")
def vat_report(
    period: str | None = typer.Option(None, "--period", "-p", help=_PERIOD_HELP),
    quarter: str | None = typer.Option(None, "--quarter", "-q", help="Alias for --period."),
    from_: str | None = typer.Option(None, "--from", help="Period start YYYY-MM-DD."),
    to: str | None = typer.Option(None, "--to", help="Period end YYYY-MM-DD."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """The period's VAT return (Swiss MWST Form 310, by Ziffer).

    Covers the whole form under the effective method: turnover and its
    deductions (200-299), every rate row of both vintages (302/303 Normalsatz,
    312/313 reduziert, 342/343 Beherbergung, 382/383 Bezugsteuer), input VAT
    split into 400/405 with the 410/415/420 corrections, and 500/510. Bookings
    whose VAT does not match net x rate are listed rather than filed.
    """
    date_from, date_to, _label = _vat_period(period or quarter, from_, to)
    _require_ledger(file)
    report = mwst_mod.compute(file, date_from, date_to)
    if as_json:
        import dataclasses

        _json_out(dataclasses.asdict(report))
        return
    mwst_mod.render(report)


@vat_app.command("export")
def vat_export(
    period: str | None = typer.Option(None, "--period", "-p", help=_PERIOD_HELP),
    quarter: str | None = typer.Option(None, "--quarter", "-q", help="Alias for --period."),
    from_: str | None = typer.Option(None, "--from", help="Period start YYYY-MM-DD."),
    to: str | None = typer.Option(None, "--to", help="Period end YYYY-MM-DD."),
    correction: bool = typer.Option(
        False,
        "--correction",
        help="A Korrekturabrechnung: it replaces the return already filed for the period.",
    ),
    issuer: Path = typer.Option(
        Path("invoicing/issuer.yaml"), "--issuer", help="Issuer config holding your UID (vat_id)."
    ),
    output_file: Path | None = _output_file(),
    file: Path = _file_option(),
):
    """The period's VAT return as the file the tax office takes by upload.

    Swiss MWST: eCH-0217 XML for the ESTV portal ("MWST abrechnen"). The same
    figures as `vat report`; refused while the report lists an error.
    """
    from datetime import datetime

    from .invoice import model as m

    date_from, date_to, label = _vat_period(period or quarter, from_, to)
    _require_ledger(file)
    if not issuer.exists():
        _fail(f"issuer config not found: {issuer} — the return carries its `vat_id` (your UID)")
    report = mwst_mod.compute(file, date_from, date_to)
    _problems(report.violations, err=True)
    xml = ech0217_mod.to_xml(
        report,
        name=config_mod.get().entity_name,
        uid=m.load_issuer(issuer).vat_id or "",
        reference=f"VAT-{label or f'{date_from}..{date_to}'}",  # the settlement's link
        generated=datetime.now(UTC),
        correction=correction,
    )
    _write_out(xml.decode(), output_file)


@vat_app.command("settle")
def vat_settle(
    period: str | None = typer.Option(None, "--period", "-p", help=_PERIOD_HELP),
    quarter: str | None = typer.Option(None, "--quarter", "-q", help="Alias for --period."),
    from_: str | None = typer.Option(None, "--from", help="Period start YYYY-MM-DD."),
    to: str | None = typer.Option(None, "--to", help="Period end YYYY-MM-DD."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Close the period: the VAT return plus the settlement transaction to paste."""
    date_from, date_to, label = _vat_period(period or quarter, from_, to)
    _require_ledger(file)
    report = mwst_mod.compute(file, date_from, date_to)
    settlement = settle_mod.build_settlement(file, report, label)
    if as_json:
        import dataclasses

        _json_out(
            {
                "report": dataclasses.asdict(report),
                "settlement": {
                    **dataclasses.asdict(settlement),
                    "text": settle_mod.settlement_text(settlement),
                },
            }
        )
        return
    mwst_mod.render(report)
    settle_mod.render_settlement(settlement)


@vat_app.command("status")
def vat_status(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Outstanding VAT owed to the ESTV (filed but unpaid), with due dates."""
    _require_ledger(file)
    cfg = config_mod.get()
    entries, problems = ledger.load(file)
    liabilities, unlinked, total, today = settle_mod.outstanding(
        file, entries=entries, problems=problems
    )
    # How the entity files *today* — a planned [[vat.change]] only counts once it
    # is in force; "none" when not registered (yet, or any more).
    phase = cfg.phase_at(today)
    method = phase.method if phase else "none"
    period_kind = phase.period if phase else ""
    if as_json:
        import dataclasses

        _json_out(
            {
                "today": str(today),
                "vat_method": method,
                "period": period_kind,  # how often this entity files
                "liabilities": [dataclasses.asdict(liab) for liab in liabilities],
                "unlinked_owed": str(unlinked),
                "total_owed": str(total),
                "violations": [dataclasses.asdict(v) for v in problems],
            }
        )
        return
    settle_mod.render_status(liabilities, unlinked, total, today, period_kind=period_kind)
    _problems(problems)


@vat_app.command("convert")
def vat_convert(
    amount: str = typer.Argument(
        ..., help="VAT amount in the invoice currency (or net price with --net)."
    ),
    currency: str = typer.Argument(..., help="Invoice currency, e.g. USD or EUR."),
    date: str = typer.Argument(
        ..., metavar="YYYY-MM-DD", help="Invoice date (picks the BAZG rate)."
    ),
    net: bool = typer.Option(
        False, "--net", help="Treat amount as the net price; apply the rate first."
    ),
    rate: str = typer.Option(
        "standard",
        "--rate",
        help="Rate class for --net/--bezugsteuer: standard | reduced | lodging "
        "(Art. 25 MWSTG). A non-standard class is tagged on the emitted posting.",
    ),
    bezugsteuer: bool = typer.Option(
        False,
        "--bezugsteuer",
        "-b",
        help="Reverse charge (Art. 45 MWSTG): amount is the net foreign invoice; "
        "emit the InputVAT + Bezugsteuer posting pair (implies --net).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Convert a foreign-currency VAT amount to a CHF InputVAT posting."""
    on = _parse_date(date)
    net = net or bezugsteuer
    try:
        amt = Decimal(amount)
    except InvalidOperation:
        typer.secho(f"ERROR: invalid amount {amount!r}", fg="red", err=True)
        raise typer.Exit(1) from None
    _require_ledger(file)

    entries, problems = ledger.load(file)
    price_map = bc_prices.build_price_map(entries)
    _problems(problems, err=True)  # a dropped `price` line can change the rate
    try:
        posting = vat_mod.convert(amt, currency, on, price_map, net=net, rate_class=rate)
    except ValueError as e:
        typer.secho(f"ERROR: {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    except vat_mod.RateUnavailable as e:
        typer.secho(
            f"ERROR: no {e.ccy}→CHF rate on or before {e.on} in {file.name}.\n"
            f"       Fetch it:  uv run quints prices sync",
            fg="red",
            err=True,
        )
        raise typer.Exit(1) from None
    text = posting.render_bezugsteuer() if bezugsteuer else posting.render()
    if as_json:
        import dataclasses

        _json_out(
            {
                **dataclasses.asdict(posting),
                "bezugsteuer": bezugsteuer,
                "posting_text": text,
                "violations": [dataclasses.asdict(v) for v in problems],
            }
        )
        return
    typer.echo(text)


# ── invoicing & receivables ───────────────────────────────────────────────────


@app.command(rich_help_panel=PANEL_INVOICING)
def invoice(
    data: Path = typer.Argument(
        ..., help="Invoice file (.yaml/.toml/.json) — or `new`, with --from and --period."
    ),
    source: Path | None = typer.Option(
        None,
        "--from",
        help="With `new`: the invoice file to copy, under the next number in its series.",
    ),
    period: str | None = typer.Option(
        None, "--period", help="With `new`: the copy's supply, e.g. 2026-08."
    ),
    on: str | None = typer.Option(
        None, "--date", metavar="YYYY-MM-DD", help="With `new`: its issue date (default: today)."
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help="Output PDF (default: filed under documents/<income account>/).",
    ),
    issuer: Path = typer.Option(
        Path("invoicing/issuer.yaml"), "--issuer", help="Issuer config (.yaml/.toml/.json)."
    ),
    customers: Path = typer.Option(
        Path("invoicing/customers.yaml"),
        "--customers",
        help="Customer registry (.yaml/.toml/.json).",
    ),
    file: Path = _file_option(),
    verify: bool = typer.Option(
        True, "--verify/--no-verify", help="Cross-check total against the ledger."
    ),
    reissue: bool = typer.Option(
        False,
        "--reissue",
        help="Render over an issued invoice (one that is booked). "
        "Needs `corrected: <date>` in the invoice file.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
):
    """Render a Swiss QR-bill invoice PDF (domestic or export).

    Once booked, an invoice is issued: its filed PDF is checked against the
    hash in the booking and never rendered again — except with --reissue."""
    from .invoice import draft as dr
    from .invoice import model as m
    from .invoice import reference as ref_mod
    from .invoice import render as r
    from .invoice import verify as v

    if str(data) == "new":
        _new_invoice(source, period, _parse_date(on) if on else Date.today(), as_json)
        return
    for p, what in [(data, "invoice file"), (issuer, "issuer config")]:
        if not p.exists():
            typer.secho(f"ERROR: {what} not found: {p}", fg="red", err=True)
            raise typer.Exit(1)

    config_mod.use_ledger(file)  # the issuer's VAT status comes from its quints.toml
    inv, iss = _load_invoice_files(data, issuer, customers)
    cfg = config_mod.get()
    # quints.toml says whether the issuer was VAT-registered on the issue date;
    # an invoice from before registration (or after it ended) carries no VAT.
    registered = cfg.liable_on(inv.issue_date)
    if out is None:
        # File the PDF the way beancount documents are filed: under the folder
        # of the account it books against, date-prefixed, next to the evidence.
        out = m.document_path(inv, dr.filing_account(inv, cfg))
    totals = r.check(inv, iss, registered)
    ref = ref_mod.payment_reference(inv, iss.account(inv.currency))
    # Read the books even under --no-verify: whether the invoice is issued
    # decides whether its PDF may be written at all.
    cc = v.cross_check(file, inv, totals) if file.exists() else None
    # Booked means issued. A booking from before quints recorded hashes has
    # none to check against, but its filed PDF is no more to be rendered over;
    # only when that PDF is missing is there nothing to protect.
    issued = bool(cc and cc.found and (cc.sha256 or out.exists()))
    if issued and not reissue:
        booked = cc.sha256 if cc else None
        digest = _verify_issued(out, inv, booked) if booked else v.sha256(out)
        if as_json:
            _json_out(_invoice_payload(inv, ref, out, totals, None, cc, None, digest, issued=True))
        elif booked:
            ui.console.print(f"[ok]Already issued[/] {out}  ·  matches its booked hash")
        else:
            ui.console.print(
                f"[ok]Already issued[/] {out}  ·  [warn]booked without a hash[/] — add it "
                f'to the {inv.number} transaction:\n    sha256: "{digest}"'
            )
        if cc and verify and not as_json:
            _print_cross_check(cc, inv, None)
        return
    if issued and inv.corrected is None:
        raise ValueError(
            f"{inv.number} is issued — a reissue has to say so. Add `corrected: <date>` to "
            f"{data}: the PDF then states that it replaces the version of {inv.issue_date}"
        )

    path, totals, payload = r.render(inv, iss, out, vat_registered=registered, cfg=cfg)
    digest = v.sha256(path)
    qr_ok = _qr_payload_ok(payload)
    if not as_json:
        _print_rendered(path, inv, totals, ref, registered, payload, qr_ok)
        if cc and cc.found and cc.sha256 != digest:
            # Reissued, or booked before quints recorded hashes.
            ui.console.print(
                f"[warn]Book this PDF's hash[/] on the {inv.number} transaction:\n"
                f'    sha256: "{digest}"'
            )
    ledger_draft = None
    if not verify:
        cc = None
    elif cc is None:
        if not as_json:
            ui.console.print("[warn]ledger not found — cross-check skipped.[/]")
    else:
        if not cc.found:
            ledger_draft = dr.build_draft(
                inv, totals, chf_rate=_chf_rate(file, inv), received=cc.received, sha256=digest
            )
        if not as_json:
            _print_cross_check(cc, inv, ledger_draft)

    if as_json:
        _json_out(
            _invoice_payload(inv, ref, path, totals, qr_ok, cc, ledger_draft, digest, issued=issued)
        )


def _new_invoice(source: Path | None, period: str | None, on: Date, as_json: bool) -> None:
    """`quints invoice new --from <file> --period <supply>`."""
    from .invoice import recurring

    if source is None or period is None:
        raise ValueError("`quints invoice new` needs --from <invoice file> and --period <supply>")
    if not source.exists():
        raise ValueError(f"invoice file not found: {source}")
    dest, inv = recurring.copy_invoice(source, period, on)
    if as_json:
        _json_out({"file": str(dest), "number": inv.number, "issue_date": inv.issue_date})
    else:
        ui.console.print(f"[ok]Wrote[/] {dest}  ·  {inv.number}  ·  quints invoice {dest}")


def _load_invoice_files(data: Path, issuer: Path, customers: Path) -> tuple[Invoice, Issuer]:
    """The invoice and the issuer — or the errors of every file that has any."""
    from .invoice import model as m

    errors: list[ValueError] = []
    registry = inv = iss = None
    try:
        registry = m.load_customers(customers) if customers.exists() else None
    except ValueError as e:
        errors.append(e)
    try:
        inv = m.load_invoice(data, registry)
    except ValueError as e:
        # With a broken registry, "no registry found" would be a second, false error.
        if not errors or isinstance(e, ValidationError):
            errors.append(e)
    try:
        iss = m.load_issuer(issuer)
    except ValueError as e:
        errors.append(e)
    if inv is None or iss is None or errors:
        raise errors[0] if len(errors) == 1 else _FileErrors(errors)
    return inv, iss


def _verify_issued(path: Path, inv: Invoice, booked: str | None) -> str:
    """The filed PDF's hash — which must be the one its booking recorded."""
    from .invoice import verify as v

    if not path.exists():
        raise ValueError(
            f"{inv.number} is issued, but its PDF is not at {path} — restore it from git, "
            "or render a corrected version with --reissue"
        )
    digest = v.sha256(path)
    if digest != booked:
        raise ValueError(
            f"{path} is not the PDF {inv.number} was issued as: its SHA-256 is {digest}, "
            f"the ledger booked {booked} — restore it from git, or book this hash if it "
            "is a reissue"
        )
    return digest


def _qr_payload_ok(payload: str | None) -> bool | None:
    """QR-bill: SPC first, EPD present — or, after it, the Swico billing
    information. EPC QR (EUR export): BCD first, SCT fourth."""
    if not payload:
        return None
    lines = payload.splitlines()
    if lines[:1] == ["BCD"]:
        return lines[3:4] == ["SCT"]
    return lines[:1] == ["SPC"] and "EPD" in lines


def _invoice_payload(
    inv: Invoice,
    ref: PaymentReference,
    path: Path,
    totals: Totals,
    qr_ok: bool | None,
    cc: CrossCheck | None,
    ledger_draft: str | None,
    sha256: str,
    *,
    issued: bool,
) -> dict[str, object]:
    """`quints invoice --json`."""
    import dataclasses

    return {
        "number": inv.number,
        "kind": inv.kind,
        "proforma": inv.proforma,
        "credit_note_for": inv.credit_note_for,
        "currency": inv.currency,
        "issue_date": inv.issue_date,
        "customer": inv.resolved_customer.name,
        "reference": ref.value,
        "reference_type": ref.kind,
        "customer_reference": inv.customer_reference,
        "pdf": str(path),
        "pdf_sha256": sha256,
        # Booked with its hash: the PDF was verified, not rendered again.
        "issued": issued,
        "totals": totals.model_dump(),
        "qr_payload_ok": qr_ok,
        "cross_check": dataclasses.asdict(cc) if cc else None,
        "ledger_draft": ledger_draft,
    }


def _print_rendered(
    path: Path,
    inv: Invoice,
    totals: Totals,
    ref: PaymentReference,
    registered: bool,
    payload: str | None,
    qr_ok: bool | None,
) -> None:
    """What was written: the PDF, its reference, VAT status and QR payload."""
    from .invoice import model as m

    kind = f"pro forma {inv.kind}" if inv.proforma else inv.kind
    if inv.credit_note_for:
        kind = f"credit note for {inv.credit_note_for}"
    ui.console.print(
        f"[ok]Wrote[/] {path}  ·  {kind}  ·  {inv.currency} {m.money(totals.amount_due)}"
    )
    ui.console.print(f"[muted]ref {ref.kind} {ref.formatted}[/]")
    if not registered:
        ui.console.print(
            f"[muted]not VAT-registered on {inv.issue_date}: no VAT charged or shown[/]"
        )
    if payload:
        name, shape = ("EPC QR", "BCD…SCT") if payload.startswith("BCD") else ("QR-bill", "SPC…EPD")
        ui.console.print(
            f"[muted]{name} payload: {f'{shape} ✓' if qr_ok else 'CHECK!'} "
            f"({len(payload.splitlines())} lines)[/]"
        )


def _print_cross_check(cc: CrossCheck, inv: Invoice, ledger_draft: str | None) -> None:
    """The invoice against its booking: the draft to paste, a match, or a conflict."""
    from .invoice import model as m

    _problems(cc.violations)
    for problem in cc.advance_problems:
        ui.console.print(
            f"[err]{problem}[/] — fix the invoice's `advances` or the receipt booking."
        )
    if not cc.found and inv.proforma:
        ui.console.print(
            f"[warn]No payment booked for pro forma {inv.number} yet[/] — when it arrives, "
            f"book it with these legs into books/<year>.bean:\n"
        )
        print(ledger_draft)
        print()
    elif not cc.found:
        ui.console.print(
            f"[warn]No ledger txn for {inv.number}[/] — paste this draft "
            f"into books/{inv.issue_date.year}.bean:\n"
        )
        print(ledger_draft)
        print()
    elif cc.ok:
        if cc.ledger_total is None:  # unreachable: found implies totals are set
            raise ValueError(f"cross-check for {inv.number} lost its ledger total")
        if inv.proforma and cc.invoice_total is not None and cc.ledger_total < cc.invoice_total:
            ui.console.print(
                f"[ok]Advance received[/] ({cc.date}): {inv.currency} "
                f"{m.money(cc.ledger_total)} of {m.money(cc.invoice_total)}"
            )
        else:
            what = "Advance received" if inv.proforma else "Ledger match"
            ui.console.print(
                f"[ok]{what}[/] ({cc.date}): {inv.currency} {m.money(cc.ledger_total)}"
            )
        if not cc.date_ok:
            ui.console.print(f"[warn]booking date {cc.date} ≠ invoice date {inv.issue_date}[/]")
    else:
        if cc.ledger_total is None or cc.invoice_total is None:
            # unreachable: found implies totals are set, but narrows the Optionals
            raise ValueError(f"cross-check for {inv.number} lost its totals")
        ui.console.print(
            f"[err]Ledger CONFLICT[/] ({cc.date}): {inv.number} is already booked "
            f"at {m.money(cc.ledger_total)} but the invoice says "
            f"{m.money(cc.invoice_total)} {inv.currency} — fix one side before issuing."
        )


@app.command(rich_help_panel=PANEL_INVOICING)
def receivables(
    at: str | None = typer.Option(
        None, "--at", metavar="YYYY-MM-DD", help="Aging as of this date (default: today)."
    ),
    consolidate: str | None = typer.Option(
        None,
        "--in",
        metavar="CCY",
        help="Consolidation currency for the grand total "
        "(default: operating currency from quints.toml).",
    ),
    remind: bool = typer.Option(
        False,
        "--remind",
        help="Write a payment reminder PDF for each overdue invoice: the open amount, "
        "a new deadline, the invoice's own payment reference.",
    ),
    days: int = typer.Option(10, "--days", help="With --remind: days until the new deadline."),
    invoices: Path = typer.Option(
        Path("invoicing"), "--invoices", help="With --remind: the folder holding the invoice files."
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Open invoices (aging) in their original currency, plus a consolidated total."""
    _require_ledger(file)
    entries, problems = ledger.load(file)
    open_invoices, consolidation, ref = recv_mod.compute(
        file, _parse_date(at) if at else None, currency=consolidate, entries=entries
    )
    problems += recv_mod.reconcile(entries, ref, config_mod.get())
    reminders = _remind(open_invoices, ref, days, invoices) if remind else []
    if as_json:
        import dataclasses

        _json_out(
            {
                "at": str(ref),
                "open": [dataclasses.asdict(o) for o in open_invoices],
                "totals": [dataclasses.asdict(ct) for ct in consolidation.totals],
                "consolidated": {
                    "currency": consolidation.currency,
                    "total": str(consolidation.grand_total),
                    "missing_rates": consolidation.missing,
                },
                "violations": [dataclasses.asdict(v) for v in problems],
                "reminders": reminders,
            }
        )
        return
    recv_mod.render(open_invoices, ref, consolidation)
    _problems(problems)
    for r in reminders:
        if r["pdf"]:
            ui.console.print(f"[ok]Reminder[/] {r['pdf']}  ·  {r['number']}  ·  due {r['due']}")
        else:
            ui.console.print(f"[warn]No reminder for {r['number']}[/] — {r['skipped']}")


def _remind(
    open_invoices: list[recv_mod.OpenInvoice], at: Date, days: int, invoices: Path
) -> list[dict[str, str | None]]:
    """A reminder PDF per overdue invoice, filed next to the invoice's own.

    Overdue: past the `due:` the ledger records, else past the invoice file's
    payment terms. An open item without an invoice file is reported, not
    guessed at."""
    from datetime import timedelta

    from .invoice import draft as dr
    from .invoice import model as m
    from .invoice import render as r

    cfg = config_mod.get()
    issuer = m.load_issuer(invoices / "issuer.yaml")
    registry_file = invoices / "customers.yaml"
    registry = m.load_customers(registry_file) if registry_file.exists() else None
    by_number: dict[str, m.Invoice] = {}
    for path in sorted(invoices.rglob("*.yaml")):  # invoices/ and any folders below
        if path.name not in ("issuer.yaml", "customers.yaml"):
            inv = m.load_invoice(path, registry)
            by_number[inv.number] = inv
    out: list[dict[str, str | None]] = []
    for o in open_invoices:
        inv = by_number.get(o.number)
        if o.open_amount <= 0:
            continue
        if inv is None or inv.currency != o.currency:
            out.append(_reminder_row(o.number, skipped=f"no invoice file in {invoices}/"))
            continue
        due = o.due_date or (
            inv.issue_date + timedelta(days=inv.terms_days) if inv.terms_days is not None else None
        )
        if due is None or due >= at:
            continue
        again = r.Reminder(on=at, due=at + timedelta(days=days), open=o.open_amount)
        filed = m.document_path(inv, dr.filing_account(inv, cfg))
        pdf = filed.with_name(f"{at.isoformat()}.{inv.customer_slug}.{inv.number}.reminder.pdf")
        registered = cfg.liable_on(inv.issue_date)
        r.render(inv, issuer, pdf, vat_registered=registered, reminder=again, cfg=cfg)
        out.append(_reminder_row(o.number, pdf=str(pdf), due=str(again.due), open=str(again.open)))
    return out


def _reminder_row(number: str, **fields: str) -> dict[str, str | None]:
    return {"number": number, "pdf": None, "due": None, "open": None, "skipped": None, **fields}


@app.command(rich_help_panel=PANEL_INVOICING)
def payables(
    at: str | None = typer.Option(
        None, "--at", metavar="YYYY-MM-DD", help="Aging as of this date (default: today)."
    ),
    consolidate: str | None = typer.Option(
        None,
        "--in",
        metavar="CCY",
        help="Consolidation currency for the grand total "
        "(default: operating currency from quints.toml).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Open supplier bills (aging by due date), plus a consolidated total."""
    _require_ledger(file)
    entries, problems = ledger.load(file)
    open_bills, consolidation, ref = pay_mod.compute(
        file,
        _parse_date(at) if at else None,
        currency=consolidate,
        entries=entries,
        problems=problems,
    )
    # Filed-but-unpaid VAT sits on PayableVAT, not the payables account: footed, not listed.
    as_of = [e for e in entries if e.date <= ref]
    _, _, vat_owed, _ = settle_mod.outstanding(file, ref, entries=as_of, problems=problems)
    if as_json:
        import dataclasses

        _json_out(
            {
                "at": str(ref),
                "open": [dataclasses.asdict(b) for b in open_bills],
                "vat_owed": str(vat_owed),
                "totals": [dataclasses.asdict(ct) for ct in consolidation.totals],
                "consolidated": {
                    "currency": consolidation.currency,
                    "total": str(consolidation.grand_total),
                    "missing_rates": consolidation.missing,
                },
                "violations": [dataclasses.asdict(v) for v in problems],
            }
        )
        return
    pay_mod.render(open_bills, ref, consolidation, vat_owed=vat_owed)
    _problems(problems)


# ── banking & reconciliation ──────────────────────────────────────────────────


class _FilesByDefault(TyperGroup):
    """`quints import <statement>…` is `quints import files <statement>…`."""

    # `ctx` untyped for the reason `_CleanErrors.invoke` gives.
    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if args and args[0] not in self.commands and args[0] != "--help":
            args = ["files", *args]
        return super().parse_args(ctx, args)


import_app = typer.Typer(
    cls=_FilesByDefault,
    no_args_is_help=True,
    help="Draft transactions from bank/PSP statements into staging/ (never books/): "
    "`quints import <statement>…` places each file under the account it belongs to.",
)
app.add_typer(import_app, name="import", rich_help_panel=PANEL_BANK)


@import_app.command("files")
def import_files(
    statements: list[Path] = typer.Argument(
        ...,
        help="Statement file(s) of any account in quints.toml: camt.053, MT940, "
        "Yapeal CSV, Wise or Stripe.",
    ),
    out: Path = typer.Option(importing_mod.DEFAULT_STAGING, "--out", help="Staging directory."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Draft statements, each under the account in quints.toml it belongs to.

    What `quints import <statement>…` runs: nobody names the bank.
    """
    _require_ledger(file)
    for statement in statements:
        if not statement.exists():
            typer.secho(f"ERROR: statement not found: {statement}", fg="red", err=True)
            raise typer.Exit(1)
    results = importing_mod.run(statements, file, out)
    if as_json:
        _json_out({"imports": [_import_payload(result, []) for result in results]})
        return
    for result in results:
        if len(results) > 1:
            typer.secho(f"{result.source}:", bold=True)
        _report_import(result)


@import_app.command("wise")
def import_wise(
    statements: list[Path] | None = typer.Argument(
        None, help="Wise statement file(s): the API's statement.json or the CAMT.053 download."
    ),
    fetch: bool = typer.Option(False, "--fetch", help="Fetch statements from the Wise API first."),
    from_: str | None = typer.Option(None, "--from", metavar="YYYY-MM-DD"),
    to: str | None = typer.Option(None, "--to", metavar="YYYY-MM-DD"),
    out: Path = typer.Option(importing_mod.DEFAULT_STAGING, "--out", help="Staging directory."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Draft the Wise balances' activity (all currencies, conversions merged)."""
    _require_ledger(file)
    if fetch:
        if not (from_ and to):
            typer.secho("ERROR: --fetch needs --from and --to.", fg="red", err=True)
            raise typer.Exit(1)
        _parse_date(from_)
        _parse_date(to)
        from beangulp_wise import ScaChallenge, WiseError

        try:
            statements = importing_mod.fetch_wise(from_, to, out)
        except WiseError as e:
            typer.secho(f"ERROR: {e}", fg="red", err=True)
            if isinstance(e, ScaChallenge):
                typer.secho(
                    "Statements are SCA-protected: upload .wise/public.pem in Wise "
                    "(Settings → API tokens → Manage public keys) and set "
                    "QUINTS_WISE_PRIVATE_KEY in .env.",
                    fg="yellow",
                    err=True,
                )
            raise typer.Exit(1) from None
        for path in statements:
            typer.echo(f"fetched {path}")
    if not statements:
        typer.secho("ERROR: pass statement file(s) or --fetch.", fg="red", err=True)
        raise typer.Exit(1)
    try:
        result = importing_mod.run_wise(list(statements), file, out)
    except ValueError as e:
        typer.secho(f"ERROR: {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    _report_import(result, as_json)


@import_app.command("stripe")
def import_stripe(
    statements: list[Path] | None = typer.Argument(
        None, help="Stripe balance-transactions JSON file(s)."
    ),
    fetch: bool = typer.Option(
        False, "--fetch", help="Fetch balance transactions from the Stripe API first."
    ),
    invoices: bool = typer.Option(
        False,
        "--invoices",
        help="Also download each charge's customer invoice PDF into inbox/.",
    ),
    from_: str | None = typer.Option(None, "--from", metavar="YYYY-MM-DD"),
    to: str | None = typer.Option(None, "--to", metavar="YYYY-MM-DD"),
    out: Path = typer.Option(importing_mod.DEFAULT_STAGING, "--out", help="Staging directory."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Draft the Stripe balance's activity (charges, monthly fees, payouts)."""
    _require_ledger(file)
    if fetch:
        if not (from_ and to):
            typer.secho("ERROR: --fetch needs --from and --to.", fg="red", err=True)
            raise typer.Exit(1)
        _parse_date(from_)
        _parse_date(to)
        try:
            statements = importing_mod.fetch_stripe(from_, to, out)
        except StripeError as e:
            typer.secho(f"ERROR: {e}", fg="red", err=True)
            typer.secho(
                "Fetching needs QUINTS_STRIPE_API_KEY in .env — a restricted key "
                "(Balance transaction sources: Read + Charges: Read, plus "
                "Invoices: Read for --invoices) for the account configured as "
                "[import.stripe] account_id.",
                fg="yellow",
                err=True,
            )
            raise typer.Exit(1) from None
        for path in statements:
            typer.echo(f"fetched {path}")
    if not statements:
        typer.secho("ERROR: pass balance-transactions JSON file(s) or --fetch.", fg="red", err=True)
        raise typer.Exit(1)
    try:
        result = importing_mod.run_stripe(list(statements), file, out)
    except ValueError as e:
        typer.secho(f"ERROR: {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    # Documents come after the drafts are already in staging, so a refused
    # correlation costs the invoice PDFs, never the import.
    docs: list[importing_mod.InvoiceDoc] = []
    if invoices:
        try:
            docs = importing_mod.fetch_stripe_invoices(list(statements), file)
        except (ValueError, StripeError) as e:
            typer.secho(f"ERROR: {e}", fg="red", err=True)
            typer.secho(
                f"The import itself succeeded — drafts are in {result.out_path}. "
                "Downloading invoices needs Invoices: Read on the key.",
                fg="yellow",
                err=True,
            )
            raise typer.Exit(1) from None
    _report_import(result, as_json, invoices=docs)


def _report_import(
    result: importing_mod.ImportResult,
    as_json: bool = False,
    *,
    invoices: list[importing_mod.InvoiceDoc] | None = None,
) -> None:
    if as_json:
        _json_out(_import_payload(result, invoices or []))
        return
    if result.violations:
        typer.secho(
            f"WARNING: {len(result.violations)} ledger error(s) — dedup against the books is "
            "unreliable: a draft may repeat an entry the ledger failed to load.",
            fg="yellow",
        )
        _problems(result.violations)
    if result.skipped_ref:
        typer.echo(f"{result.skipped_ref} entr(ies) already imported (reference match) — skipped.")
    if result.already_staged:
        typer.secho(
            f"WARNING: {len(result.already_staged)} draft(s) already in staging from an "
            "earlier import — move each to books/ once (no staging file was overwritten).",
            fg="yellow",
        )
    _print_import_matches(result)
    if result.drafts:
        typer.secho(f"{len(result.drafts)} draft(s) → {result.out_path}", fg="green")
        for draft in result.drafts:
            typer.echo(f"  {draft.flag} {draft.date}  {draft.postings[0].units}  {draft.payee}")
    else:
        typer.echo("No new drafts.")
    for balance in result.balances:
        typer.echo(f"Closing balance assertion: {balance.date} {balance.amount} (in staging file).")
    if invoices:
        typer.secho(f"{len(invoices)} customer invoice(s):", fg="green")
        for doc in invoices:
            where = _relative(doc.path)
            if doc.skipped:
                typer.echo(f"  invoice {doc.number} → already filed as {where} — skipped")
            else:
                typer.echo(f"  invoice {doc.number} → {where}  ({doc.txn_id}, {doc.matched_by})")
    for period in result.fee_tax_periods:
        typer.secho(
            f"Stripe charged VAT on its {period} fees: pull that month's tax invoice from "
            "the Dashboard (Settings → Plans and fees → Invoice history, published by the "
            "10th) — it has no API, and the quarterly VAT close needs it.",
            fg="yellow",
        )


def _import_payload(
    result: importing_mod.ImportResult, invoices: list[importing_mod.InvoiceDoc]
) -> dict[str, object]:
    """`quints import … --json`."""
    import dataclasses

    from beancount.core import data

    def txn(t: data.Transaction) -> dict[str, object]:
        u = t.postings[0].units
        return {
            "date": str(t.date),
            "flag": t.flag,
            "payee": t.payee,
            "narration": t.narration,
            "amount": u.number if u else None,
            "currency": u.currency if u else None,
            "note": importing_mod.note(t),  # set on every `!` match: what to confirm
        }

    return {
        "source": result.source,
        "staging_file": str(result.out_path) if result.out_path else None,
        "skipped_ref": result.skipped_ref,
        "drafts": [txn(t) for t in result.drafts],
        "legacy_matches": [{**txn(t), "booked": str(d)} for t, d in result.legacy_matches],
        "receivable_matches": [{**txn(t), "invoice": n} for n, t in result.receivable_matches],
        "payable_matches": [{**txn(t), "bill": n} for n, t in result.payable_matches],
        "vat_matches": [{**txn(t), "period": n} for n, t in result.vat_matches],
        "fee_tax_periods": result.fee_tax_periods,
        "violations": [dataclasses.asdict(v) for v in result.violations],
        "already_staged": result.already_staged,
        "invoices": [dataclasses.asdict(d) for d in invoices],
        "balances": [
            {
                "date": str(b.date),
                "account": b.account,
                "amount": b.amount.number,
                "currency": b.amount.currency,
            }
            for b in result.balances
        ],
    }


def _print_import_matches(result: importing_mod.ImportResult) -> None:
    """Drafts the import already matched: booked, invoices, bills, VAT periods."""
    if result.legacy_matches:
        typer.echo(
            f"{len(result.legacy_matches)} entr(ies) matched already-booked postings "
            f"(amount within ±{importing_mod.LEGACY_WINDOW_DAYS}d):"
        )
        for draft, booked in result.legacy_matches:
            units = draft.postings[0].units
            typer.echo(f"  {draft.date}  {units}  {draft.payee}  → booked {booked}")
    linked = (
        (result.receivable_matches, "open invoices (receivable clearing drafted)"),
        (result.payable_matches, "open supplier bills (payable clearing drafted)"),
        (result.vat_matches, "filed VAT periods (settlement link drafted)"),
    )
    for matches, what in linked:
        if not matches:
            continue
        typer.secho(f"{len(matches)} payment(s) matched {what}:", fg="green")
        for number, draft in matches:
            line = f"  {draft.date}  {draft.postings[0].units}  ^{number}"
            note = importing_mod.note(draft)
            typer.echo(line + (f"  ! {note}" if note else ""))


@app.command(rich_help_panel=PANEL_BANK)
def match(
    staging: Path | None = typer.Option(
        None, "--staging", help="Staging directory (default: ./staging)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Match staging drafts and inbox documents to invoices and bookings (scored)."""
    _require_ledger(file)
    results = match_mod.compute(file, staging_dir=staging)
    if as_json:
        import dataclasses

        _json_out({"matches": [dataclasses.asdict(m) for m in results]})
        return
    match_mod.render(results)


@app.command(rich_help_panel=PANEL_BANK)
def inbox(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Inventory inbox/ documents: filename hints, duplicates, already-linked."""
    _require_ledger(file)
    docs = inbox_mod.compute(file)
    if as_json:
        import dataclasses

        _json_out({"inbox": [dataclasses.asdict(d) for d in docs]})
        return
    inbox_mod.render(docs)


@app.command("replacement-voucher", rich_help_panel=PANEL_BANK)
def replacement_voucher(
    entry: str = typer.Argument(
        ...,
        metavar="FILE:LINE",
        help="The transaction, as `quints check` names it, e.g. books/2026.bean:27.",
    ),
    claimant: str | None = typer.Option(None, "--claimant", help="Who incurred the expense."),
    purpose: str | None = typer.Option(
        None,
        "--purpose",
        help="What was bought and its business purpose (the trip, the client, the event).",
    ),
    reason: str | None = typer.Option(
        None, "--reason", help="Why there is no receipt (lost on the trip, machine without one)."
    ),
    payment_proof: str | None = typer.Option(
        None,
        "--payment-proof",
        help="What evidences the payment: a reference or a path, "
        "e.g. the card statement and its line.",
    ),
    lang: str | None = typer.Option(
        None,
        "--lang",
        "-l",
        help="Voucher language: de, fr or it "
        "(default: [report] language when it is one of them, else de).",
    ),
    on: str | None = typer.Option(
        None, "--date", metavar="YYYY-MM-DD", help="The voucher's date (default: today)."
    ),
    confirm_over_limit: bool = typer.Option(
        False,
        "--confirm-over-limit",
        help="Confirm a voucher above [replacement_voucher] max_amount.",
    ),
    file: Path = _file_option(),
):
    """Write a replacement voucher (Eigenbeleg) for one expense whose receipt is gone.

    One PDF for one transaction, in German, French or Italian, for the person
    who paid to sign. It is filed under documents/, and the transaction gets
    the #replacement-voucher tag, a ^RV link, `document:` and `payment_proof:`.
    Refused when the transaction posts input VAT: none is reclaimed on a
    replacement voucher (Art. 26 MWSTG / LTVA / LIVA). Asks for what is not
    passed as a flag. A person attests these answers: look for a duplicate of
    the receipt first.
    """
    from . import replacement_voucher as rv

    _require_ledger(file)
    cfg = config_mod.get()
    if lang is not None and lang not in rv.LABELS:
        raise ValueError(
            f"--lang {lang}: a replacement voucher is printed in {', '.join(rv.LABELS)}"
        )
    lang = lang or (cfg.report_language if cfg.report_language in rv.LABELS else "de")
    voucher = rv.find(file, entry, cfg)
    try:
        answers = {
            key: (given or "").strip() or typer.prompt(question).strip()
            for key, given, question in (
                ("claimant", claimant, "Who incurred the expense"),
                ("purpose", purpose, "What was bought, and for which business purpose"),
                ("reason", reason, "Why there is no receipt"),
                ("payment_proof", payment_proof, "What evidences the payment"),
            )
        }
        if empty := [f"--{key.replace('_', '-')}" for key, value in answers.items() if not value]:
            raise ValueError(f"{', '.join(empty)}: empty — the claimant states each of the four")
        if voucher.chf > cfg.voucher_max_amount:
            typer.secho(
                f"WARNING: CHF {voucher.chf:.2f} is above the replacement-voucher limit of "
                f"CHF {cfg.voucher_max_amount:.2f} ([replacement_voucher] max_amount). An "
                "auditor will ask about it: look for a duplicate of the receipt first.",
                fg="yellow",
                err=True,
            )
            if not confirm_over_limit and not typer.confirm("Write the voucher anyway?", err=True):
                _fail("not confirmed: nothing was written.")
    except typer.Abort:
        # A prompt with nobody to answer it: an agent, a script, CI.
        _fail(
            "a question was left unanswered and nothing was written. Not at a terminal? "
            "Pass --claimant, --purpose, --reason and --payment-proof, and "
            "--confirm-over-limit for an amount above the limit."
        )
    path = rv.issue(
        file, voucher, **answers, lang=lang, on=_parse_date(on) if on else Date.today(), cfg=cfg
    )
    ui.console.print(
        f"[ok]Wrote[/] {_relative(path)}  ·  {voucher.number}  ·  "
        f"{voucher.currency} {voucher.amount:.2f}\n"
        f"Tagged {entry} #{rv.TAG} and linked the voucher. "
        "Nothing to print or sign: `quints check` validates the entry."
    )


@app.command(rich_help_panel=PANEL_BANK)
def iban(
    number: str | None = typer.Argument(
        None, metavar="IBAN", help="IBAN to check. Omit to check the issuer config."
    ),
    bic: str | None = typer.Option(None, "--bic", help="BIC/SWIFT to check against the IBAN."),
    issuer: Path = typer.Option(
        Path("invoicing/issuer.yaml"), "--issuer", help="Issuer config (.yaml/.toml/.json)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
):
    """Check an IBAN and its BIC — or every account in the issuer config.

    A BIC cannot be derived from an IBAN: the mapping lives in a bank registry
    that changes, and a wrong-but-plausible BIC is what gets a payment sent
    back. So this checks what you were given and says where to get the rest.
    """
    import dataclasses

    from .invoice import bank

    checks = [("", bank.check(number, bic))] if number else _issuer_checks(issuer)
    if as_json:
        _json_out(
            {
                "ok": all(c.ok for _, c in checks),
                "checks": [{"label": label, **dataclasses.asdict(c)} for label, c in checks],
            }
        )
        raise typer.Exit(0 if all(c.ok for _, c in checks) else 1)

    for label, c in checks:
        _print_bank_check(label, c)
    raise typer.Exit(0 if all(c.ok for _, c in checks) else 1)


def _issuer_checks(issuer: Path) -> list[tuple[str, BankCheck]]:
    """Every IBAN (and QR-IBAN) in the issuer config, with its BIC."""
    from .invoice import bank
    from .invoice import model as m

    if not issuer.exists():
        typer.secho(
            f"ERROR: pass an IBAN, or an issuer config to check (not found: {issuer})",
            fg="red",
            err=True,
        )
        raise typer.Exit(1)
    checks: list[tuple[str, BankCheck]] = []
    for currency, acct in sorted(m.load_issuer(issuer).bank.items()):
        # A QR-IBAN is only ever paid inside the Swiss QR-bill scheme,
        # which carries no BIC — checked, but not held to that rule.
        if acct.qr_iban:
            checks.append((f"{currency} (QR-IBAN)", bank.check(acct.qr_iban, acct.bic)))
        if acct.iban:
            checks.append((f"{currency}", bank.check(acct.iban, acct.bic)))
    if not checks:
        typer.secho(f"ERROR: no bank accounts configured in {issuer}", fg="red", err=True)
        raise typer.Exit(1)
    return checks


def _print_bank_check(label: str, c: BankCheck) -> None:
    from rich.padding import Padding

    head = f"[bold]{c.formatted}[/]" + (f"  [muted]{label}[/]" if label else "")
    ui.console.print(head)
    if c.iid:
        ui.console.print(f"  [muted]country {c.country} · institution (IID) {c.iid}[/]")
    elif c.country:
        ui.console.print(f"  [muted]country {c.country}[/]")
    ui.console.print(f"  BIC/SWIFT  [bold]{c.bic}[/]" if c.bic else "  BIC/SWIFT  [warn]—[/]")
    # These sentences are long enough to wrap; Padding keeps the wrapped
    # lines indented with the block instead of back at the margin.
    for note in c.notes:
        ui.console.print(Padding(f"[warn]note[/] {note}", (0, 0, 0, 2)))
    for problem in c.problems:
        ui.console.print(Padding(f"[err]✗[/] {problem}", (0, 0, 0, 2)))
    if c.ok and not c.notes:
        ui.console.print("  [ok]✓ IBAN and BIC both check out[/]")


# ── reports & year-end ────────────────────────────────────────────────────────

report_app = typer.Typer(
    no_args_is_help=True,
    help="Statutory statements grouped by the Swiss KMU chart of accounts (OR Art. 959a/959b).",
)
app.add_typer(report_app, name="report", rich_help_panel=PANEL_REPORTS)


@report_app.command()
def bilanz(
    at: str = typer.Option(..., "--at", metavar="YYYY-MM-DD", help="Report date."),
    from_: str | None = typer.Option(
        None,
        "--from",
        metavar="YYYY-MM-DD",
        help="Fiscal year start (default: 1 January of --at's year).",
    ),
    lang: str = _lang_option(),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Balance sheet (Bilanz, OR Art. 959a) grouped by KMU codes."""
    _parse_date(at)
    if from_:
        _parse_date(from_)
    _require_ledger(file)
    _emit(kmu_mod.compute_bilanz(file, at, date_from=from_), kmu_mod.render_bilanz, lang, as_json)


@report_app.command()
def erfolg(
    from_: str | None = typer.Option(None, "--from", metavar="YYYY-MM-DD"),
    to: str | None = typer.Option(None, "--to", metavar="YYYY-MM-DD"),
    year: int | None = typer.Option(None, "--year", help="Shortcut for a calendar year."),
    lang: str = _lang_option(),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Income statement (Erfolgsrechnung, OR Art. 959b) grouped by KMU codes."""
    date_from, date_to = _period(from_, to, year)
    _require_ledger(file)
    _emit(kmu_mod.compute_erfolg(file, date_from, date_to), kmu_mod.render_erfolg, lang, as_json)


@report_app.command()
def konten(
    from_: str | None = typer.Option(None, "--from", metavar="YYYY-MM-DD"),
    to: str | None = typer.Option(None, "--to", metavar="YYYY-MM-DD"),
    year: int | None = typer.Option(None, "--year", help="Shortcut for a calendar year."),
    lang: str = _lang_option(),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Per-KMU-code transaction listings (Kontoblätter) — auditor detail."""
    date_from, date_to = _period(from_, to, year)
    _require_ledger(file)
    _emit(kmu_mod.compute_konten(file, date_from, date_to), kmu_mod.render_konten, lang, as_json)


@report_app.command()
def statements(
    year: int = typer.Option(..., "--year", help="Fiscal year."),
    at: str | None = typer.Option(
        None,
        "--at",
        metavar="YYYY-MM-DD",
        help="Fiscal year end, the balance-sheet date (default: <year>-12-31).",
    ),
    from_: str | None = typer.Option(
        None, "--from", metavar="YYYY-MM-DD", help="Fiscal year start (default: <year>-01-01)."
    ),
    lang: str = _lang_option(),
    out: Path | None = typer.Option(None, "--out", "-o", help="Output PDF path."),
    file: Path = _file_option(),
):
    """Bilanz + Erfolgsrechnung as one PDF for the Treuhänder/auditor.

    Both cover the same fiscal year, `--from` to `--at`.
    """
    from . import report_pdf

    _require_ledger(file)
    date_from = from_ or f"{year}-01-01"
    balance_date = at or f"{year}-12-31"
    _parse_date(date_from)
    _parse_date(balance_date)
    lang = _report_lang(lang)
    bilanz_report, erfolg_report, prior = report_pdf.statements(
        file, date_from, balance_date, prior=from_ is None
    )
    out = out or Path(f"statements-{year}-{lang}.pdf")
    path = report_pdf.render_pdf(
        bilanz_report,
        erfolg_report,
        lang,
        out,
        ledger_path=file,
        cfg=config_mod.get(),
        prior=prior,
    )
    typer.secho(f"Wrote {path}", fg="green")
    if prior is None and from_ is None:
        typer.secho(
            f"No figures for {year - 1} in the books, so the statements have no "
            "prior-year column (Art. 958d Abs. 2 OR). If the company existed then, "
            f"date the opening balances {year - 1}-12-31 instead of {year}-01-01.",
            fg="yellow",
        )
    if bilanz_report.violations:
        typer.secho("The statements list these problems in the books at the top:", fg="yellow")
        _problems(bilanz_report.violations)


@report_app.command()
def bundle(
    year: int | None = typer.Option(None, "--year", help="A calendar fiscal year."),
    from_: str | None = typer.Option(None, "--from", metavar="YYYY-MM-DD"),
    to: str | None = typer.Option(None, "--to", metavar="YYYY-MM-DD"),
    lang: str | None = typer.Option(
        None, "--lang", "-l", help="Languages, e.g. en,de (default from quints.toml)."
    ),
    out: Path = typer.Option(..., "--out", "-o", help="Directory to write the files into."),
    as_json: bool = typer.Option(False, "--json", help="Print the manifest as JSON."),
    file: Path = _file_option(),
):
    """Every statutory file for a fiscal year, in one call.

    The statements PDF and the Bilanz, Erfolgsrechnung and Konten text per
    language, the Bilanz and Erfolgsrechnung JSON, and the MWST JSON of every
    VAT period in the range. Not a gate: run `quints check` first.
    """
    import dataclasses

    from . import bundle as bundle_mod

    date_from, date_to = _period(from_, to, year)
    _require_ledger(file)
    langs = [_report_lang(x.strip()) for x in (lang or config_mod.get().report_language).split(",")]
    manifest = bundle_mod.write(
        file, date_from, date_to, langs, out, calendar_year=year is not None
    )
    if as_json:
        _json_out(dataclasses.asdict(manifest))
        return
    for name in manifest.files:
        typer.echo(str(out / name))


close_app = typer.Typer(
    no_args_is_help=True,
    help="Year-end close: the readiness checklist and the depreciation entry.",
)
app.add_typer(close_app, name="close", rich_help_panel=PANEL_REPORTS)


@close_app.command("check")
def close_check(
    year: int = typer.Option(..., "--year", help="Fiscal year to close."),
    strict: bool = typer.Option(
        False, "--strict", help="Exit 1 while an item fails (the CI / agent gate)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Alias for --output-format json."),
    output_format: diagnostics.OutputFormat = _output_format(),
    output_file: Path | None = _output_file(),
    file: Path = _file_option(),
):
    """Is the fiscal year ready to close? One line per item, pass/warn/fail.

    Reports by default and exits 0 — the list is a to-do list, and a year
    mid-close is the normal case. `--strict` turns a failing item into exit 1.
    A CI runner's format (--output-format) annotates the ledger item's
    problems at their file and line, after the checklist.
    """
    import dataclasses

    _require_ledger(file)
    checklist = closing_mod.check(file, year)
    fmt = diagnostics.OutputFormat.json if as_json else output_format
    if fmt not in ("text", "json"):
        if output_file is not None or fmt in ("github", "azure"):
            closing_mod.render_check(checklist)  # beside workflow commands, or the artifact
        summary = (
            f"quints close check {year}: {checklist.failed} item(s) failing, "
            f"{checklist.warned} to review."
        )
        found = checklist.violations
        _runner_report(fmt, found, file, f"quints close check {year}", summary, output_file)
    elif fmt == "json":
        import json

        payload = {
            "year": checklist.year,
            "at": checklist.at,
            "ok": checklist.ok,
            "failed": checklist.failed,
            "warned": checklist.warned,
            "items": [dataclasses.asdict(i) for i in checklist.items],
            "violations": [diagnostics.as_dict(d) for d in checklist.violations],
        }
        _write_out(json.dumps(payload, indent=2, default=str) + "\n", output_file)
    else:
        closing_mod.render_check(checklist)
    if strict and not checklist.ok:
        raise typer.Exit(1)


@close_app.command("depreciation")
def close_depreciation(
    year: int = typer.Option(..., "--year", help="Fiscal year to depreciate."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Print the year's depreciation entry to paste (Art. 960a OR).

    Rates and methods come from the `depreciation*:` metadata on the
    fixed-asset `open` directives; maxima from the ESTV Merkblatt A/1995.
    Never writes the ledger — and re-running after booking prints a zero delta.
    """
    import dataclasses

    _require_ledger(file)
    plan = closing_mod.compute_depreciation(file, year)
    if as_json:
        _json_out(
            {
                "year": plan.year,
                "at": plan.at,
                "total": plan.total,
                "warnings": plan.warnings,
                "assets": [
                    {**dataclasses.asdict(a), "delta": a.delta, "book_after": a.book_after}
                    for a in plan.assets
                ],
                "text": closing_mod.depreciation_text(plan),
            }
        )
        return
    closing_mod.render_depreciation(plan)


# ── rates & FX ────────────────────────────────────────────────────────────────

prices_app = typer.Typer(
    no_args_is_help=True,
    help="Price database (daily FX rates from any beanprice source; BAZG by default).",
)
app.add_typer(prices_app, name="prices", rich_help_panel=PANEL_RATES)
fx_app = typer.Typer(no_args_is_help=True, help="FX helpers (year-end revaluation).")
app.add_typer(fx_app, name="fx", rich_help_panel=PANEL_RATES)


@prices_app.command("sync")
def prices_sync(
    out: Path | None = typer.Option(
        None, "--out", help="Price file (default: [ledger].prices from quints.toml, prices.bean)."
    ),
    from_: str | None = typer.Option(
        None,
        "--from",
        help="Repair: re-check every day from this date, even days already verified.",
    ),
    source: str | None = typer.Option(
        None,
        "--source",
        help="beanprice source module (default: [prices].source from quints.toml, beanprice_bazg).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
):
    """Fetch daily rates into the price file (full precision, resumable, gap-aware).

    What to fetch comes from the ledger's commodity `price:` metadata — the
    same declarations bean-price reads — or, when the ledger declares none,
    from [prices] in quints.toml. Every run extends each currency forward to
    today AND fills interior gaps; days the source has no rate for (weekends,
    holidays) are checked once and recorded as verified in the file header.
    The file is written as rates arrive, so an interrupted sync resumes where
    it left off.
    With --from DATE: re-check the whole range, ignoring the verified record.
    """
    cfg = config_mod.get()
    out = out if out is not None else cfg.ledger_prices
    repair = _parse_date(from_) if from_ else None
    jobs, warnings, unusable = _price_jobs(cfg, source)
    for warning in warnings:
        typer.secho(f"WARNING: {warning}", fg="yellow", err=True)
    result = _sync_with_progress(
        out,
        quiet=as_json,
        repair_from=repair,
        currencies=cfg.prices_currencies,
        source=source if source is not None else cfg.prices_source,
        quote=cfg.operating_currency,
        tickers=dict(cfg.prices_tickers),
        jobs=jobs,
    )
    if as_json:
        _json_out(
            {
                "file": str(out),
                "wrote": result.wrote,
                "added": result.added,
                "per_currency": {
                    ccy: {
                        "added": s.added,
                        "healed": s.healed,
                        "unavailable": s.unavailable,
                        "had_through": s.last,
                    }
                    for ccy, s in result.per_currency.items()
                },
                "warnings": warnings,
            }
        )
        if unusable:
            raise typer.Exit(1)
        return
    _print_sync(result, out)
    if unusable:
        _fail(f"{len(unusable)} commodit(ies) with unusable `price:` metadata were not synced.")


def _print_sync(result: prices_mod.SyncResult, out: Path) -> None:
    for ccy, s in result.per_currency.items():
        where = f"had through {s.last}" if s.last else "was empty"
        healed = f", {s.healed} gap day(s) healed" if s.healed else ""
        typer.echo(f"{ccy}: +{s.added} rate(s){healed} ({where}).")
        if s.unavailable:
            typer.secho(
                f"{ccy}: {s.unavailable} day(s) unavailable from the source — retried next sync.",
                fg="yellow",
                err=True,
            )
    if result.wrote:
        typer.secho(f"Wrote {result.added} new price(s) to {out.name} (sorted).", fg="green")
    else:
        typer.echo(f"{out.name} already current.")


def _price_jobs(
    cfg: config_mod.Config, source: str | None
) -> tuple[list[prices_mod.SyncJob] | None, list[str], list[str]]:
    """(jobs, warnings, unusable specs) — bean-price mode, or None for config mode.

    Commodity `price:` metadata declares what to fetch; --source forces
    config mode, and a metadata-less ledger falls back to it too. Warnings are
    listed and go into --json; an unusable `price:` spec also fails the run.
    """
    warnings: list[str] = []
    unusable: list[str] = []
    if source is not None or not cfg.ledger_main.exists():
        return None, warnings, unusable
    entries, loaded = ledger.load(cfg.ledger_main)
    warnings += [v.located for v in loaded]

    def bad_meta(ccy: str, message: str) -> None:
        unusable.append(f"{ccy}: unusable price metadata, not synced — {message}")

    jobs = prices_mod.jobs_from_ledger(entries, on_error=bad_meta) or None
    warnings += unusable
    if loaded and jobs is None:
        warnings.append(
            f"{cfg.ledger_main.name} has loader errors and no usable `price:` metadata — "
            "syncing the [prices] currencies from quints.toml instead"
        )
    return jobs, warnings, unusable


def _sync_with_progress(out: Path, *, quiet: bool, **kwargs: Any) -> prices_mod.SyncResult:
    """prices.sync with a live per-currency bar (stderr, transient) unless ``quiet``.

    Sources without a bulk endpoint fetch one request per day per currency,
    so a backfill takes a while.
    """
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        TaskID,
        TextColumn,
        TimeRemainingColumn,
    )

    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("days"),
        TimeRemainingColumn(),
        console=ui.err_console,
        transient=True,
        disable=quiet,
    ) as bars:
        tasks: dict[str, TaskID] = {}

        def on_progress(ccy: str, done: int, total: int) -> None:
            if ccy not in tasks:
                tasks[ccy] = bars.add_task(ccy, total=total)
            bars.update(tasks[ccy], completed=done)

        return prices_mod.sync(out, progress=on_progress, **kwargs)


@fx_app.command("revalue")
def fx_revalue(
    at: str = typer.Option(
        ..., "--at", metavar="YYYY-MM-DD", help="Revaluation date (usually 12-31)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    file: Path = _file_option(),
):
    """Print the year-end FX revaluation transaction(s) to paste (Art. 960 OR)."""
    _parse_date(at)
    _require_ledger(file)
    entries, problems = ledger.load(file)
    # First: a dropped `price` line is the likeliest cause of RateUnavailable.
    _problems(problems, err=True)  # stderr — stdout is the transaction to paste
    try:
        revaluations = fx_mod.compute(file, at, entries=entries)
    except fx_mod.RateUnavailable as e:
        typer.secho(
            f"ERROR: {e}.\n       Fetch rates:  uv run quints prices sync", fg="red", err=True
        )
        raise typer.Exit(1) from None
    if as_json:
        import dataclasses

        _json_out(
            {
                "at": at,
                "revaluations": [{**dataclasses.asdict(r), "delta": r.delta} for r in revaluations],
                "violations": [dataclasses.asdict(v) for v in problems],
            }
        )
        return
    fx_mod.render(revaluations, at)


@app.command(rich_help_panel=PANEL_INVOICING)
def schema(
    out: Path = typer.Option(
        Path("invoicing/schema"), "--out", "-o", help="Directory for the generated JSON Schemas."
    ),
):
    """Write JSON Schemas for the invoice, issuer and customers files, and quints.toml.

    Point an editor at them (yaml-language-server modeline, taplo `#:schema`)
    for completion and validation; any future UI can consume the same
    contract. The same schemas are published on the docs site, so scaffolded
    files reference them without running this command."""
    import json as _json

    from .invoice import model as m

    out.mkdir(parents=True, exist_ok=True)
    for name, document in [
        ("invoice", m.Invoice.model_json_schema()),
        ("issuer", m.Issuer.model_json_schema()),
        ("customers", m.CustomerRegistry.model_json_schema()),
        ("quints", config_mod.json_schema()),
    ]:
        path = out / f"{name}.schema.json"
        path.write_text(_json.dumps(document, indent=2) + "\n")
        ui.console.print(f"[ok]Wrote[/] {path}")
    ui.console.print(f"[muted]Also hosted at {config_mod.DOCS_URL}/schema/[/]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
