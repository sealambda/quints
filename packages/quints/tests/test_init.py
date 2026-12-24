"""Tests for `quints init` — the deterministic project scaffolder.

The keystone check is `test_generated_ledger_reports_expected_numbers`: it
scaffolds a project with the sample quarter and runs the reporting commands
against it, asserting known figures. That is the end-to-end smoke test the CI
`pytest` job exercises on every push.
"""

import json
import re
import subprocess
import tomllib
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from quints import config, init, kmu, ledger, mwst, payables, receivables
from quints.cli import app

runner = CliRunner()

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
REPO = Path(__file__).resolve().parents[3]


def _example_answers() -> init.Answers:
    return init.load_answers(EXAMPLES / "answers.toml")


def _files(answers: init.Answers) -> dict[str, str]:
    return {f.path.name: f.content for f in init.plan(answers)}


def test_plan_is_deterministic():
    answers = init.Answers(include_samples=True, importers=("ubs", "wise"))
    assert init.plan(answers) == init.plan(answers)


def test_backbone_accounts_carry_known_kmu_codes():
    # Every account the backbone opens carries a code the chart names for
    # that legal form: a bare code on a statement means the scaffold drifted.
    for legal_form in ("gmbh", "ag", "einzelfirma"):
        chart = _files(init.Answers(legal_form=legal_form, importers=("ubs", "wise", "stripe")))[
            "accounts.bean"
        ]
        codes = re.findall(r'kmu: "(\d{4})"', chart)
        assert codes, "backbone emitted no accounts"
        unnamed = [c for c in codes if kmu.kmu_name(c, "en", legal_form) == c]
        assert not unnamed, f"{legal_form}: kmu codes the chart does not name: {unnamed}"


def test_backbone_opens_the_trade_payables_account():
    # `quints payables` reads the account named in quints.toml; the chart has
    # to open it, with the KMU code the statutory statements roll it up to.
    for legal_form, component in (("gmbh", "GmbH"), ("einzelfirma", "Einzelfirma")):
        files = _files(init.Answers(legal_form=legal_form))
        account = f"Liabilities:CH:{component}:Payable:Trade"
        assert f'open {account}\n  kmu: "2000"' in files["accounts.bean"]
        assert f'payable = "{account}"' in files["quints.toml"]


def test_backbone_opens_yapeal_account(tmp_path: Path):
    # A configured yapeal importer must get its bank account opened, or the
    # first drafted-and-completed statement fails `quints check` with an
    # unknown-account error.
    answers = init.Answers(importers=("yapeal",))
    files = _files(answers)
    assert config.YapealImport().account in files["accounts.bean"]
    init.write(tmp_path, init.plan(answers))
    _entries, errors = ledger.load_entries(tmp_path / "main.bean")
    assert not errors, errors


def test_backbone_opens_the_year_end_accounts(tmp_path: Path):
    # `quints close depreciation` needs somewhere to book from and to: a
    # fixed asset carrying the depreciation vocabulary, and KMU 6800.
    answers = init.Answers(legal_form="einzelfirma")
    chart = _files(answers)["accounts.bean"]
    assert "Assets:CH:Einzelfirma:FixedAssets:Equipment" in chart
    assert 'kmu: "1510"' in chart and 'kmu: "6800"' in chart
    assert "Expenses:CH:Einzelfirma:Depreciation" in chart
    for key in ("depreciation", "depreciation_rate", "depreciation_category", "residual"):
        assert f"{key}: " in chart
    assert "Merkblatt A/1995" in chart  # where the rate ceiling comes from
    init.write(tmp_path, init.plan(answers))
    _entries, errors = ledger.load_entries(tmp_path / "main.bean")
    assert not errors, errors


def test_generated_close_section_drives_the_depreciation_helper(tmp_path: Path):
    from quints import closing

    answers = init.Answers(entity_name="Klara AG", legal_form="ag")
    init.write(tmp_path, init.plan(answers))
    cfg = config.load(tmp_path / "quints.toml")
    assert cfg.depreciation_account == "Expenses:CH:AG:Depreciation"
    assert cfg.depreciation_method == "direct" and cfg.depreciation_prorata == "full"
    assert cfg.receivable_review_days == 90
    # The scaffolded asset is understood by the close helper (nothing bought
    # yet, so nothing to write down — but the metadata parses).
    plan = closing.compute_depreciation(tmp_path / "main.bean", 2026, cfg)
    assert [a.account for a in plan.assets] == ["Assets:CH:AG:FixedAssets:Equipment"]
    assert plan.assets[0].max_rate == Decimal("25")  # Merkblatt: Geschäftsmobiliar
    assert not plan.warnings and plan.total == Decimal("0")


def test_agent_payload_covers_the_year_end():
    agents = _files(init.Answers(include_samples=True, importers=("ubs",)))["AGENTS.md"]
    assert "quints close check --year 2026" in agents
    assert "quints close depreciation --year 2026" in agents
    assert "quints fx revalue --at 2026-12-31" in agents
    assert "1 January 2027 or later" in agents  # the assertion date that counts
    assert "Merkblatt A/1995" in agents


def test_agent_payload_reminds_to_replace_yapeal_iban():
    agents = _files(init.Answers(include_samples=True, importers=("yapeal",)))["AGENTS.md"]
    assert "the placeholder IBAN under `[import.yapeal]`" in agents


def test_generated_quints_toml_loads_back_through_config(tmp_path: Path):
    # The emitted quints.toml must parse with the production config loader.
    init.write(tmp_path, init.plan(init.Answers(entity_name="Round GmbH", importers=("wise",))))
    cfg = config.load(tmp_path / "quints.toml")
    assert cfg.entity_name == "Round GmbH"
    assert cfg.import_wise is not None
    assert cfg.import_wise.account_map["EUR"].endswith("Wise:EUR")


def test_write_refuses_overwrite_without_force(tmp_path: Path):
    files = init.plan(init.Answers())
    first = init.write(tmp_path, files)
    assert first.written and not first.skipped
    second = init.write(tmp_path, files)
    assert not second.written and second.skipped
    forced = init.write(tmp_path, files, force=True)
    assert forced.written and not forced.skipped


def test_rejects_an_unknown_vat_method():
    # `saldo` is supported now — see test_saldo.py for the acceptance tests.
    with pytest.raises(init.InitError, match="unknown vat_method"):
        init.plan(init.Answers(vat_method="pauschal"))


def test_rejects_a_report_language_quints_has_no_wording_for():
    with pytest.raises(init.InitError, match="unknown report_language 'es'"):
        init.plan(init.Answers(report_language="es"))
    assert init.plan(init.Answers(report_language="it"))


def test_rejects_unknown_legal_form():
    with pytest.raises(init.InitError, match="Personengesellschaft"):
        init.plan(init.Answers(legal_form="personengesellschaft"))


def test_einzelfirma_gets_the_official_klasse_28_variant():
    # The veb.ch KMU Kontenrahmen prints a distinct equity block for
    # Einzelunternehmen: no share capital, but 2820 contributions and
    # 2850 Privat. The namespace marker follows the legal form.
    files = _files(init.Answers(legal_form="einzelfirma", include_samples=True))
    chart = files["accounts.bean"]
    assert ":CH:Einzelfirma:" in chart and "GmbH" not in chart
    assert "Capital:Share" not in chart
    assert 'kmu: "2820"' in chart and 'kmu: "2850"' in chart
    assert "Eigenkapital" not in chart  # comments render the English names
    # The sample opening entry books an owner contribution, not share capital.
    books = files["2026.bean"]
    assert "Equity:CH:Einzelfirma:Contributions" in books
    toml = files["quints.toml"]
    assert 'legal_form = "einzelfirma"' in toml
    assert 'entity_marker = ":CH:Einzelfirma:"' in toml


def test_the_vat_accounts_carry_the_codes_the_chart_gives_them():
    # 1170 and 1171 split the input tax as Ziffer 400 and 405 do; 2201 is the
    # Abrechnungskonto the settlement moves the period's VAT to.
    chart = _files(init.Answers())["accounts.bean"]
    assert 'open Assets:CH:GmbH:Tax:InputVAT:Material CHF\n  kmu: "1170"' in chart
    assert 'open Assets:CH:GmbH:Tax:InputVAT CHF\n  kmu: "1171"' in chart
    assert 'open Liabilities:CH:GmbH:Tax:OutputVAT CHF\n  kmu: "2200"' in chart
    assert 'open Liabilities:CH:GmbH:Tax:PayableVAT CHF\n  kmu: "2201"' in chart


def test_ag_marker_and_labels():
    files = _files(init.Answers(legal_form="ag", entity_name="Example AG"))
    assert ":CH:AG:" in files["accounts.bean"]
    assert "Equity:CH:AG:Capital:Share" in files["accounts.bean"]
    assert kmu.kmu_name("2800", "de", "ag") == "Aktienkapital"
    assert kmu.label("share_capital", "de", "einzelfirma") == "Eigenkapital"
    assert kmu.kmu_name("2800", "de") == "Stammkapital"  # GmbH stays the default


def test_generated_pyproject_declares_quints(tmp_path: Path):
    files = _files(init.Answers(entity_name="Round GmbH"))
    raw = tomllib.loads(files["pyproject.toml"])
    assert raw["project"]["name"] == "round-gmbh"
    assert "quints" in raw["project"]["dependencies"]
    assert raw["tool"]["uv"]["package"] is False


def test_einzelfirma_ledger_loads_and_reports(tmp_path: Path):
    # The einzelfirma scaffold must be as runnable as the GmbH one: kmu plugin
    # clean, and the sample quarter reports the same EBIT.
    answers = init.Answers(entity_name="Jane Doe", legal_form="einzelfirma", include_samples=True)
    init.write(tmp_path, init.plan(answers))
    main = tmp_path / "main.bean"
    _entries, errors = ledger.load_entries(main)
    assert not errors, errors
    cfg = config.load(tmp_path / "quints.toml")
    assert cfg.legal_form == "einzelfirma"
    assert cfg.entity_marker == ":CH:Einzelfirma:"
    erfolg = kmu.compute_erfolg(main, "2026-01-01", "2026-12-31", cfg)
    assert erfolg.result == Decimal("896.00")
    bilanz = kmu.compute_bilanz(main, "2026-12-31", cfg)
    assert bilanz.legal_form == "einzelfirma"
    assert bilanz.total_assets == bilanz.total_liabilities_equity


def test_rejects_unknown_importer():
    with pytest.raises(init.InitError):
        init.plan(init.Answers(importers=("paypal",)))


def test_examples_project_is_in_sync():
    # The committed examples/ is regenerated, never hand-edited:
    # `quints init --answers examples/answers.toml` must reproduce it exactly.
    for f in init.plan(_example_answers()):
        if not f.content:  # directory-marker .gitkeep files
            continue
        committed = EXAMPLES / f.path
        # The CI file pins the quints that wrote it: a release moves only that.
        pinned = re.compile(r"@v\d+\.\d+\.\d+\b")
        assert pinned.sub("@vX", committed.read_text()) == pinned.sub("@vX", f.content), (
            f"{f.path} is stale — regenerate examples/ from answers.toml"
        )


def test_generated_ledger_reports_expected_numbers(tmp_path: Path):
    # Acceptance smoke test — scaffold with samples, then every headline report
    # must agree on known figures. See test_mwst for the same conventions.
    answers = init.Answers(entity_name="Smoke GmbH", importers=("wise",), include_samples=True)
    init.write(tmp_path, init.plan(answers))
    main = tmp_path / "main.bean"

    _entries, errors = ledger.load_entries(main)
    assert not errors, "bean-check / kmu plugin found errors in the generated ledger"

    cfg = config.load(tmp_path / "quints.toml")

    report = mwst.compute(main, "2026-07-01", "2026-09-30", cfg)
    assert report.z303_tax == Decimal("81.00")  # 8.1% output VAT on 1000 CHF
    assert report.z383_tax == Decimal("7.53")  # Bezugsteuer (Form 310 ab 2024)
    assert report.z405 == Decimal("7.53")  # its deduction: übriger Betriebsaufwand
    assert report.z299 == Decimal("1000.00")  # domestic turnover
    assert report.z221 == Decimal("470.00")  # export: 500 EUR @ 0.94

    erfolg = kmu.compute_erfolg(main, "2026-01-01", "2026-12-31", cfg)
    # revenue 1470 − IT expense 94 − the bookkeeping bill 480
    assert erfolg.ebit == Decimal("896.00")
    assert erfolg.result == Decimal("896.00")

    open_inv, _cons, _at = receivables.compute(main, Date(2026, 12, 31), cfg)
    assert [o.number for o in open_inv] == ["INV2026015"]
    assert open_inv[0].open_amount == Decimal("500.00")
    assert open_inv[0].currency == "EUR"

    # The sample supplier bill is the one thing still owed, aged against the
    # `due:` it carries.
    open_bills, _pcons, _pat = payables.compute(main, Date(2026, 12, 31), cfg)
    assert [b.number for b in open_bills] == ["TM-2026-4711"]
    assert open_bills[0].open_amount == Decimal("480.00")
    assert open_bills[0].due_date == Date(2026, 9, 19)
    assert open_bills[0].keyed_by == payables.KEY_BILL


def test_sample_invoices_render_and_reconcile(tmp_path: Path):
    # --samples must make the invoice generator testable out of the box: a
    # domestic QR-bill and a reverse-charge export, both reconciling against
    # the sample quarter's ^INV… bookings.
    from quints.invoice import model as im
    from quints.invoice import render as ir
    from quints.invoice import verify as iv

    answers = init.Answers(entity_name="Smoke GmbH", include_samples=True)
    init.write(tmp_path, init.plan(answers))
    main = tmp_path / "main.bean"
    registry = im.load_customers(tmp_path / "invoicing/customers.yaml")
    issuer = im.load_issuer(tmp_path / "invoicing/issuer.yaml")
    # The sample issuer is Sealambda's real identity — independent of the
    # entity the books are scaffolded for (the checklist says to replace it).
    assert issuer.name == "Sealambda GmbH"
    # The scaffolded wordmark must resolve regardless of the test's cwd.
    cfg = config.load(tmp_path / "quints.toml")
    wordmark = tmp_path / "brand" / "wordmark.svg"
    assert cfg.brand.logo == wordmark and wordmark.exists()

    domestic = im.load_invoice(tmp_path / "invoicing/invoices/acme-2026-07.yaml", registry)
    _path, totals, payload = ir.render(domestic, issuer, tmp_path / "acme.pdf", cfg=cfg)
    assert payload is not None and payload.splitlines()[0] == "SPC"  # QR part present
    cc = iv.cross_check(main, domestic, totals)
    assert cc.found and cc.ok and cc.date_ok

    export = im.load_invoice(tmp_path / "invoicing/invoices/globex-2026-08.yaml", registry)
    _path, totals, payload = ir.render(export, issuer, tmp_path / "globex.pdf", cfg=cfg)
    assert payload is not None and payload.splitlines()[0] == "BCD"  # EPC QR, not a QR-bill
    cc = iv.cross_check(main, export, totals)
    assert cc.found and cc.ok and cc.date_ok


def _enable_qr_iban(issuer_yaml: Path) -> None:
    """Exactly the edit the scaffold's own comments (and media/generate.sh) ask for."""
    text = issuer_yaml.read_text()
    edited = text.replace("    # qr_iban:", "    qr_iban:").replace(
        "    # qr_reference_id:", "    qr_reference_id:"
    )
    assert edited != text
    issuer_yaml.write_text(edited)


def test_sample_issuer_pays_by_scor_until_the_qr_iban_lines_are_enabled(tmp_path: Path):
    """Both reference schemes, through the scaffold a user actually gets.

    As shipped, the CHF account has only the regular IBAN: the QR-bill carries
    an RF creditor reference paid into it. Uncommenting the two QR-IBAN lines —
    the edit the file's own comments describe — switches it to a QR reference
    paid into the QR-IBAN, bank identification first, invoice digits last. The
    sample QR-IBAN carries a QR-IID a real bank owns (PostFinance, 30000): the
    Guidelines' own 31999 sample belongs to nobody, and validators that check
    the bank master — UBS's QR-bill portal, for one — reject it."""
    from stdnum.ch import esr

    from quints.invoice import bank, qr
    from quints.invoice import model as im
    from quints.invoice.reference import decode_qrr, format_reference, make_qrr, make_scor

    init.write(tmp_path, init.plan(init.Answers(entity_name="Smoke GmbH", include_samples=True)))
    registry = im.load_customers(tmp_path / "invoicing/customers.yaml")
    inv_file = tmp_path / "invoicing/invoices/acme-2026-07.yaml"
    inv = im.load_invoice(inv_file, registry)
    issuer_yaml = tmp_path / "invoicing/issuer.yaml"

    def payload(issuer: im.Issuer) -> tuple[str, str, str]:
        # Swiss QR Code layout: the account is line 3; reference type and
        # reference sit right before the unstructured message and the trailer.
        lines = qr.payload(qr.build_bill(inv, issuer, issuer.account("CHF"), im.compute(inv)))
        rows = lines.splitlines()
        end = rows.index("EPD")
        return rows[3], rows[end - 3], rows[end - 2]

    def cli_reference_type(issuer: Path) -> str:
        res = runner.invoke(
            app,
            [
                "invoice",
                str(inv_file),
                "--issuer",
                str(issuer),
                "--customers",
                str(tmp_path / "invoicing/customers.yaml"),
                "--out",
                str(tmp_path / "out.pdf"),
                "--no-verify",
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        return json.loads(res.output)["reference_type"]

    # Scenario B, as scaffolded: regular IBAN, creditor reference.
    issuer = im.load_issuer(issuer_yaml)
    account, ref_type, ref = payload(issuer)
    assert (account, ref_type, ref) == ("CH9300762011623852957", "SCOR", make_scor("INV2026014"))
    assert ref == "RF47INV2026014"
    assert cli_reference_type(issuer_yaml) == "SCOR"

    # Scenario A: uncomment the two lines → QR-IBAN, QR reference.
    _enable_qr_iban(issuer_yaml)
    issuer = im.load_issuer(issuer_yaml)
    account, ref_type, ref = payload(issuer)
    assert account == "CH5730000123000889012"
    assert bank.iid(account) == "30000"  # a QR-IID a real bank owns (PostFinance)
    assert bank.check(account, "POFICHBEXXX").ok  # what `quints iban` would report
    assert ref_type == "QRR" and ref == make_qrr("INV2026014", "123456")
    assert esr.is_valid(ref) and decode_qrr(ref) == "INV2026014"
    assert ref.startswith("123456") and ref[-8:-1] == "2026014"  # bank id first, digits last
    assert format_reference("QRR", ref) == "12 34561 00841 17000 00202 60143"  # as in the docs
    assert cli_reference_type(issuer_yaml) == "QRR"


def test_cli_scaffold_to_invoice_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # The exact steps a new user types, through the CLI: `quints init …
    # --samples`, then `quints invoice` on each sample invoice inside the
    # project. Guards the whole chain — invoicing/ lands on disk, quints.toml
    # resolves from the cwd, the QR-bill renders, the ledger cross-check
    # matches. Einzelfirma on purpose: its account namespace differs from the
    # built-in defaults, so a config-resolution regression can't hide.
    proj = tmp_path / "jane-books"
    res = runner.invoke(
        app,
        [
            "init",
            str(proj),
            "--name",
            "Jane Doe",
            "--legal-form",
            "einzelfirma",
            "--lang",
            "en",
            "--vat-method",
            "effective",
            "--samples",
        ],
    )
    assert res.exit_code == 0, res.output
    for rel in (
        "invoicing/issuer.yaml",
        "invoicing/customers.yaml",
        "brand/wordmark.svg",
        "invoicing/invoices/acme-2026-07.yaml",
        "invoicing/invoices/globex-2026-08.yaml",
    ):
        assert (proj / rel).exists(), f"scaffold did not create {rel}:\n{res.output}"

    monkeypatch.chdir(proj)
    # Rendered invoices are filed per the beancount documents convention:
    # documents/<income account tree>/<date>.<customer>.<number>.pdf.
    income = proj / "documents/Income/CH/Einzelfirma/Consulting/External"
    for invoice_file, filed in (
        ("acme-2026-07", income / "Domestic/2026-07-02.acme.INV2026014.pdf"),
        ("globex-2026-08", income / "Export/2026-08-05.globex.INV2026015.pdf"),
    ):
        res = runner.invoke(app, ["invoice", f"invoicing/invoices/{invoice_file}.yaml"])
        assert res.exit_code == 0, res.output
        assert "Ledger match" in res.output, res.output
        assert filed.exists(), res.output


def test_no_invoicing_files_without_samples():
    assert not any(f.path.parts[0] == "invoicing" for f in init.plan(init.Answers()))


def test_agent_payload_is_loaded_and_accurate():
    # CLAUDE.md @-includes AGENTS.md so Claude Code sessions start with the
    # instructions in context; the commands AGENTS.md quotes must be complete
    # (konten needs a period), and the sample checklist only appears when
    # there is sample data to replace.
    files = _files(init.Answers(include_samples=True, importers=("ubs", "wise")))
    assert files["CLAUDE.md"] == "@AGENTS.md\n"
    agents = files["AGENTS.md"]
    assert "quints report konten --year 2026" in agents
    # both halves of the loop, and the machine-readable roster
    assert "quints payables --json" in agents
    assert "A **supplier bill** is booked when it arrives" in agents
    assert 'bill: "BILL-4711"' in agents and "due: 2026-09-19" in agents
    assert "Sample data — replace before the books are real" in agents
    assert "QUINTS_WISE_API_TOKEN" in agents
    assert "quints import stripe" not in agents  # only the configured roster
    bare = _files(init.Answers())["AGENTS.md"]
    assert "Sample data" not in bare
    assert "quints.toml` (supported: bank.<yours>, yapeal, wise, stripe)" in bare


PLUGIN = Path(init.__file__).parent / "agent_plugin"


def test_skills_are_scaffolded_for_every_agent():
    # Claude Code reads .claude/skills/, Codex .agents/skills/: the same
    # files in both, with the only frontmatter every agent parses.
    skills = {str(f.path): f.content for f in init.plan(init.Answers()) if "skills" in f.path.parts}
    names = sorted(p.name for p in (PLUGIN / "skills").iterdir())
    assert names == ["book-expense", "close-vat-period", "reconcile"]
    for name in names:
        source = (PLUGIN / "skills" / name / "SKILL.md").read_text()
        assert skills[f".agents/skills/{name}/SKILL.md"] == source
        assert skills[f".claude/skills/{name}/SKILL.md"] == source
        front = yaml.safe_load(source.split("---\n")[1])
        assert set(front) == {"name", "description"}
        assert front["name"] == name  # the Agent Skills spec: name = folder
        # Bare `quints`, never a launcher: the agent may run quints from pipx.
        assert "uv run" not in source and "uvx" not in source
    assert len(skills) == 2 * len(names)


def test_skills_install_refreshes_only_the_skills(tmp_path: Path):
    books = tmp_path / "books"
    assert runner.invoke(app, ["init", str(books), "--yes", "--no-git"]).exit_code == 0
    stale = books / ".claude/skills/reconcile/SKILL.md"
    stale.write_text("an older version")
    (books / "AGENTS.md").write_text("edited by hand")
    result = runner.invoke(app, ["skills", "install", str(books), "--json"])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.output)["written"]) == 6
    assert stale.read_text() == (PLUGIN / "skills/reconcile/SKILL.md").read_text()
    assert (books / "AGENTS.md").read_text() == "edited by hand"
    # Outside a quints project it writes nothing.
    result = runner.invoke(app, ["skills", "install", str(tmp_path)])
    assert result.exit_code == 1
    assert not (tmp_path / ".claude").exists()


def test_plugin_text_names_no_agent_or_settings_file():
    # Claude's plugin directory refuses a version whose text names one, gives
    # setup steps, or holds a token its word match reads as a web address
    # (`.xxx` is a real top-level domain) or as an odd link (`[[table]]`).
    banned = re.compile(
        r"AGENTS\.md|CLAUDE\.md|\.claude|\.agents|settings\.json"
        r"|(?i:install)|git clone|\.xxx\b|\[\["
    )
    for page in PLUGIN.rglob("*.md"):
        assert not banned.search(page.read_text()), page


def test_plugin_manifests_point_at_the_packaged_skills():
    # The marketplace installs the folder `quints init` copies from, and its
    # version follows quints: Claude Code only updates a plugin on a new version.
    repo = REPO
    marketplace = json.loads((repo / ".claude-plugin/marketplace.json").read_text())
    # Books enable the plugin as `quints@<this name>`, so a rename breaks them.
    # Not the owner's name: an org's own marketplace would claim that one.
    assert marketplace["name"] == "quints"
    (entry,) = marketplace["plugins"]
    # The folder in the source tree: `PLUGIN` is its installed copy, which is
    # the same folder only in an editable install.
    assert (repo / entry["source"]).resolve() == repo / "packages/quints/src/quints/agent_plugin"
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    pyproject = tomllib.loads((repo / "packages/quints/pyproject.toml").read_text())
    assert manifest["name"] == entry["name"] == "quints"
    assert manifest["version"] == pyproject["project"]["version"]


def test_invoicing_yaml_carries_hosted_schema_modeline():
    files = _files(init.Answers(include_samples=True))
    for name, schema in [
        ("issuer.yaml", "issuer"),
        ("customers.yaml", "customers"),
        ("acme-2026-07.yaml", "invoice"),
        ("globex-2026-08.yaml", "invoice"),
    ]:
        first = files[name].splitlines()[0]
        assert first == (
            f"# yaml-language-server: $schema={config.DOCS_URL}/schema/{schema}.schema.json"
        ), f"{name} lacks the schema modeline: {first}"


def test_gitignore_keeps_documents_tree_committed():
    # A blanket *.pdf ignore would silently exclude documents/ — the filed
    # sources and rendered invoices the ledger links to must be committable.
    gitignore = _files(init.Answers())[".gitignore"]
    assert "*.pdf" not in gitignore
    assert "/staging/" in gitignore


def test_cli_init_commits_pristine_scaffold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # No git identity is configured in CI — provide one via the environment.
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "quints test")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "test@example.invalid")
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--yes", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["git"] == {"initialized": True, "committed": True, "detail": ""}
    assert (proj / ".git").is_dir()
    log = subprocess.run(  # noqa: S603 — fixed git argv in a test
        ["git", "-C", str(proj), "log", "--format=%s"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    assert log.stdout.strip() == "Scaffold books with quints init"
    status = subprocess.run(  # noqa: S603 — fixed git argv in a test
        ["git", "-C", str(proj), "status", "--porcelain"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    assert status.stdout == ""  # the initial commit captured the whole scaffold


def test_cli_init_never_nests_a_repo_inside_one(tmp_path: Path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)  # noqa: S603, S607
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--yes", "--json"])
    assert res.exit_code == 0, res.output
    git = json.loads(res.output)["git"]
    assert git["initialized"] is False and "already inside" in git["detail"]
    assert not (proj / ".git").exists()


def test_cli_init_no_git_opts_out(tmp_path: Path):
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--yes", "--no-git", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["git"] is None
    assert not (proj / ".git").exists()


def test_cli_init_without_tty_aborts_cleanly_before_writing(tmp_path: Path):
    # `init` prompts for unanswered questions; with no stdin (agent, script,
    # CI) the prompt aborts — that must happen BEFORE anything is written, so
    # a failed run never leaves a half-scaffolded project. Non-interactive
    # callers pass the full flag set, --yes, or --answers.
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--samples"])
    assert res.exit_code != 0
    assert not proj.exists()
    assert "--questions" in res.output  # says where the questions are listed


def test_cli_init_questions_lists_what_an_agent_must_answer(tmp_path: Path):
    # An agent can't be prompted: `--questions --json` hands it the
    # questionnaire. Every listed flag must be one `init` really accepts, and
    # answering them all scaffolds without a prompt and without --yes.
    res = runner.invoke(app, ["init", "--questions", "--json"])
    assert res.exit_code == 0, res.output
    listed = json.loads(res.output)["questions"]
    assert all(q["source"] for q in listed)
    # GitHub Actions makes rich colour the help, which splits a flag's name
    # with escape codes: compare the text, not the styling.
    styled = runner.invoke(app, ["init", "--help"], terminal_width=200).output
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", styled)
    assert all(q["flag"] in help_text for q in listed)

    flags = {q["key"]: q["flag"] for q in listed}
    proj = tmp_path / "books"
    argv = ["init", str(proj), "--no-git", "--json"]
    argv += [flags["legal_form"], "einzelfirma", flags["entity_name"], "Jane Doe"]
    argv += [flags["report_language"], "de", flags["vat_registered_since"], "no"]
    done = runner.invoke(app, argv)
    assert done.exit_code == 0, done.output
    # The resolved answers are echoed, so the caller can show a human what
    # the books were scaffolded as.
    echoed = json.loads(done.output)["answers"]
    assert echoed["legal_form"] == "einzelfirma"
    assert echoed["vat_registered"] is False


def test_cli_version_flag():
    # `quints --version` must report the installed distribution's version —
    # the first thing to check when a scaffold is missing newer files.
    from importlib.metadata import version

    res = runner.invoke(app, ["--version"])
    assert res.exit_code == 0
    assert res.output.strip() == version("quints")


def test_cli_init_answers_file_and_force(tmp_path: Path):
    # Guards the CLI wiring: --answers is non-interactive, --json is stable,
    # and a second run without --force skips rather than clobbers.
    answers = tmp_path / "answers.toml"
    answers.write_text('entity_name = "CLI GmbH"\nimporters = ["ubs"]\n')
    target = tmp_path / "proj"

    res = runner.invoke(app, ["init", str(target), "--answers", str(answers), "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["entity"] == "CLI GmbH"
    assert any(p.endswith("main.bean") for p in payload["written"])
    assert (target / "quints.toml").exists()

    again = runner.invoke(app, ["init", str(target), "--answers", str(answers), "--json"])
    assert json.loads(again.output)["written"] == []  # nothing overwritten without --force


def test_cli_init_answers_file_directory_is_one_error_line(tmp_path: Path):
    # An --answers path naming a directory must read as one `ERROR:` line,
    # like a missing file does -- never as a traceback.
    res = runner.invoke(app, ["init", "--answers", str(tmp_path), "--yes"])
    assert res.exit_code == 1
    assert res.stderr.startswith("ERROR: answer-file is a directory:")
    assert "Traceback" not in res.stderr


def test_cli_init_missing_answers_file_is_one_error_line(tmp_path: Path):
    res = runner.invoke(app, ["init", "--answers", str(tmp_path / "nope.toml"), "--yes"])
    assert res.exit_code == 1
    assert res.stderr.startswith("ERROR: answer-file not found:")
    assert "Traceback" not in res.stderr


def test_ci_defaults_to_github_pinned_to_this_quints(tmp_path: Path):
    from quints import __version__

    files = {str(f.path): f.content for f in init.plan(init.Answers())}
    workflow = files[".github/workflows/books.yml"]
    assert f"sealambda/quints/actions/check@v{__version__}" in workflow
    assert f"sealambda/quints/.github/workflows/statements.yml@v{__version__}" in workflow
    assert ".gitlab-ci.yml" not in files


def test_statements_workflow_fits_the_scaffolds_grant():
    # GitHub refuses to start a run (startup_failure, every event, even with
    # the job's `if:` false) when a called workflow declares a permission the
    # caller job doesn't grant.
    import yaml

    files = {str(f.path): f.content for f in init.plan(init.Answers())}
    grant = yaml.safe_load(files[".github/workflows/books.yml"])["jobs"]["statements"][
        "permissions"
    ]
    called = yaml.safe_load((REPO / ".github/workflows/statements.yml").read_text())
    declared = [called.get("permissions")] + [
        job.get("permissions") for job in called["jobs"].values()
    ]
    for perms in filter(None, declared):
        for scope, level in perms.items():
            ok = level == "none" or grant.get(scope) in (level, "write")
            assert ok, f"statements.yml declares {scope}: {level}, the scaffold grants {grant}"


def test_ci_guide_pins_this_quints():
    # The guide's snippets are copied into books repos: an old pin keeps an old bug.
    from quints import __version__

    pins = set(
        re.findall(r"sealambda/quints/\S+@v([\d.]+)", (REPO / "docs/guides/ci.md").read_text())
    )
    assert pins == {__version__}, "bump the @vX.Y.Z pins in docs/guides/ci.md to this release"


def test_ci_gitlab_reports_code_quality_and_none_writes_nothing():
    gitlab = {str(f.path): f.content for f in init.plan(init.Answers(ci="gitlab"))}
    ci = gitlab[".gitlab-ci.yml"]
    assert "--output-format gitlab --output-file gl-code-quality.json" in ci
    assert "codequality: gl-code-quality.json" in ci and "report bundle" in ci
    assert ".github/workflows/books.yml" not in gitlab
    none = {str(f.path) for f in init.plan(init.Answers(ci="none"))}
    assert not any("gitlab" in p or ".github" in p for p in none)
    with pytest.raises(init.InitError, match="unknown ci"):
        init.plan(init.Answers(ci="jenkins"))


def test_ci_answer_from_file_and_flag(tmp_path: Path):
    assert init.answers_from_mapping({"ci": "GitLab"}).ci == "gitlab"
    assert init.answers_from_mapping({}).ci == "github"
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--yes", "--no-git", "--ci", "none", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["answers"]["ci"] == "none"
    assert not (proj / ".github").exists() and not (proj / ".gitlab-ci.yml").exists()
