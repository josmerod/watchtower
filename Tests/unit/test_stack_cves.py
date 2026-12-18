"""Unit tests for the KEV-vs-self-hosted-stack cross (T-081).

Covers the pure matcher (``src/etl/security/stack_cves.py``), the
``security_latest.json`` envelope round-trip, the Security tab's "🧰 Tu stack"
card/match list, and the ETL's alert wiring: the rules are half of what a run
owes, and a store that fails ends the run (T-386). Fixtures only — no network,
and every rule-store assertion runs against ``tmp_path`` files.
"""

import json

import pytest

from src.alerts import rules_store
from src.etl.security import security_feeds_etl as etl
from src.etl.security.stack_cves import VENDOR_ALIASES, match_stack_to_kev, total_stack_matches
from src.web.dashboard.components import security_tab


def _kev(cve: str, product: str, date: str = "2026-08-26", ransomware: str = "Known", vendor: str = "Acme") -> dict:
    """Build one normalized ``cisa_kev`` record as persisted by the ETL."""
    return {
        "source": "cisa_kev",
        "title": f"🔴 {cve} — {product}",
        "link": f"https://nvd.nist.gov/vuln/detail/{cve}",
        "published": date,
        "summary": f"RCE — vendor: {vendor} · ransomware use: {ransomware}",
        "severity": "known-exploited",
        "cve": cve,
        "vendor": vendor,
        "product": product,
        "ransomware_use": ransomware,
    }


class TestMatcherAliases:
    """Every stack repo matches its KEV product aliases (case-insensitive)."""

    def test_home_assistant_aliases(self):
        records = [_kev("CVE-2026-0001", "HASSIO"), _kev("CVE-2026-0002", "Home Assistant")]
        matches = match_stack_to_kev(records)
        assert [g["repo"] for g in matches] == ["home-assistant/core"]
        assert [c["cve"] for c in matches[0]["cves"]] == ["CVE-2026-0001", "CVE-2026-0002"]
        assert matches[0]["service_label"] == "home-assistant"

    def test_each_service_matches_its_product(self):
        cases = [
            ("n8n-io/n8n", "n8n"),
            ("immich-app/immich", "Immich"),
            ("jellyfin/jellyfin", "JellyFin Media Server"),
            ("justarchinet/archisteamfarm", "ArchiSteamFarm"),
            ("haveagitgat/tdarr", "Tdarr"),
        ]
        for repo, product in cases:
            matches = match_stack_to_kev([_kev("CVE-2026-0009", product)])
            assert [g["repo"] for g in matches] == [repo], product

    def test_case_insensitive_and_multitoken_products(self):
        matches = match_stack_to_kev([_kev("CVE-2026-0010", "N8N WORKFLOW AUTOMATION")])
        assert [g["repo"] for g in matches] == ["n8n-io/n8n"]

    def test_match_entry_shape(self):
        matches = match_stack_to_kev([_kev("CVE-2026-0011", "n8n", date="2026-09-01", ransomware="Unknown")])
        entry = matches[0]["cves"][0]
        assert entry == {
            "cve": "CVE-2026-0011",
            "product": "n8n",
            "dateAdded": "2026-09-01",
            "title": "🔴 CVE-2026-0011 — n8n",
            "ransomware": "Unknown",
        }


class TestMatcherNoFalsePositives:
    """Similar-but-unrelated product names must never match."""

    def test_n8n_enterprise_unrelated_does_not_match(self):
        matches = match_stack_to_kev([_kev("CVE-2026-0100", "n8nenterprise-unrelated")])
        assert matches == []

    def test_generic_words_do_not_match(self):
        records = [
            _kev("CVE-2026-0101", "Virtual Assistant Pro"),
            _kev("CVE-2026-0102", "Steam Farm Simulator"),
            _kev("CVE-2026-0103", "Immicharts Navigation Suite"),
            _kev("CVE-2026-0104", "Jellyfish Server"),
        ]
        assert match_stack_to_kev(records) == []

    def test_unrelated_products_yield_empty(self):
        records = [_kev("CVE-2026-0105", "FortiOS"), _kev("CVE-2026-0106", "Windows SMB"), _kev("CVE-2026-0107", "")]
        assert match_stack_to_kev(records) == []

    def test_news_records_are_ignored_by_caller_contract(self):
        # Non-KEV records lack product/cve and cannot match even if passed in.
        assert match_stack_to_kev([{"source": "krebs", "title": "n8n breach news"}]) == []


class TestMatcherGrouping:
    """Grouping, ordering and dedupe semantics."""

    def test_only_repos_with_matches_are_returned_in_registry_order(self):
        records = [_kev("CVE-2026-0200", "Tdarr"), _kev("CVE-2026-0201", "n8n")]
        repos = [g["repo"] for g in match_stack_to_kev(records)]
        assert repos == ["n8n-io/n8n", "haveagitgat/tdarr"]  # STACK_REPOS order

    def test_duplicate_cve_deduped_per_repo(self):
        records = [_kev("CVE-2026-0202", "n8n"), _kev("CVE-2026-0202", "n8n automation")]
        matches = match_stack_to_kev(records)
        assert [c["cve"] for c in matches[0]["cves"]] == ["CVE-2026-0202"]

    def test_kev_order_preserved_newest_first(self):
        records = [_kev("CVE-2026-0203", "n8n", date="2026-09-01"), _kev("CVE-2026-0204", "n8n", date="2026-09-02")]
        cves = match_stack_to_kev(records)[0]["cves"]
        assert [c["dateAdded"] for c in cves] == ["2026-09-01", "2026-09-02"]

    def test_custom_stack_repos_override(self):
        custom = [{"owner": "acme", "repo": "widget", "label": "Widget"}]
        assert match_stack_to_kev([_kev("CVE-2026-0205", "n8n")], stack_repos=custom) == []
        assert match_stack_to_kev([_kev("CVE-2026-0206", "n8n")], stack_repos=custom + [{"owner": "n8n-io", "repo": "n8n", "label": "n8n"}])[0]["repo"] == "n8n-io/n8n"

    def test_total_stack_matches_counts_across_groups(self):
        records = [_kev("CVE-2026-0207", "n8n"), _kev("CVE-2026-0208", "jellyfin"), _kev("CVE-2026-0209", "jellyfin")]
        assert total_stack_matches(match_stack_to_kev(records)) == 3
        assert total_stack_matches([]) == 0

    def test_vendor_aliases_cover_every_stack_repo(self):
        from src.etl.github.stack_releases_etl import STACK_REPOS

        keys = {f"{r['owner']}/{r['repo']}".lower() for r in STACK_REPOS}
        assert keys == set(VENDOR_ALIASES)


class TestEnvelopeRoundTrip:
    """save_security_entries writes the envelope the tab loader expects."""

    def test_save_writes_envelope_with_stack_matches(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        entries = [_kev("CVE-2026-0300", "n8n"), {"source": "krebs", "title": "News"}]
        matches = match_stack_to_kev([entries[0]])
        etl.save_security_entries(entries, matches)

        payload = json.loads((tmp_path / "data" / "security" / "security_latest.json").read_text(encoding="utf-8"))
        assert set(payload) == {"generated_at", "items", "stack_matches"}
        assert payload["items"] == entries
        assert payload["stack_matches"] == matches
        assert payload["generated_at"]

    def test_save_without_matches_defaults_to_empty_list(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        etl.save_security_entries([{"source": "krebs", "title": "News"}])
        payload = json.loads((tmp_path / "data" / "security" / "security_latest.json").read_text(encoding="utf-8"))
        assert payload["stack_matches"] == []

    def test_empty_entries_skip_write(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        etl.save_security_entries([])
        assert not (tmp_path / "data" / "security" / "security_latest.json").exists()

    def test_tab_loader_reads_envelope_written_by_etl(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        entries = [_kev("CVE-2026-0301", "n8n")]
        etl.save_security_entries(entries, match_stack_to_kev(entries))
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
        loaded_entries, loaded_matches = security_tab._load_feed()
        assert loaded_entries == entries
        assert loaded_matches[0]["repo"] == "n8n-io/n8n"

    def test_tab_loader_still_reads_legacy_flat_list(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True)
        (data_dir / "security_latest.json").write_text(json.dumps([{"source": "cisa_kev", "title": "old"}]), encoding="utf-8")
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
        entries, matches = security_tab._load_feed()
        assert entries == [{"source": "cisa_kev", "title": "old"}]
        assert matches == []

    def test_tab_loader_missing_or_broken_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
        assert security_tab._load_feed() == ([], [])
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True)
        (data_dir / "security_latest.json").write_text("{not json", encoding="utf-8")
        assert security_tab._load_feed() == ([], [])


class TestTabStackSection:
    """The 🧰 Tu stack card: calm state and highlighted match list."""

    def _write_feed(self, tmp_path, monkeypatch, payload):
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "security_latest.json").write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))

    def test_calm_state_when_no_matches(self, tmp_path, monkeypatch):
        self._write_feed(tmp_path, monkeypatch, {"items": [], "stack_matches": []})
        layout = str(security_tab.render_security_tab())
        assert "0 CVEs explotados afectan a tu stack" in layout
        assert "CVEs que afectan a TU stack" not in layout

    def test_matches_render_with_badge_link_product_date_ransomware(self, tmp_path, monkeypatch):
        matches = [
            {
                "repo": "home-assistant/core",
                "service_label": "home-assistant",
                "cves": [
                    {
                        "cve": "CVE-2026-0400",
                        "product": "HASSIO",
                        "dateAdded": "2026-08-20",
                        "title": "🔴 CVE-2026-0400 — HASSIO",
                        "ransomware": "Known",
                    }
                ],
            }
        ]
        self._write_feed(tmp_path, monkeypatch, {"items": [_kev("CVE-2026-0400", "HASSIO")], "stack_matches": matches})
        layout = str(security_tab.render_security_tab())
        assert "🧰 Tu stack" in layout
        assert "1" in layout and "CVEs explotados activamente afectan a tu stack" in layout
        assert "CVEs que afectan a TU stack" in layout
        assert "home-assistant" in layout and "HASSIO" in layout
        assert "https://nvd.nist.gov/vuln/detail/CVE-2026-0400" in layout
        assert "2026-08-20" in layout and "Ransomware" in layout
        # Existing sections stay intact.
        assert "Vulnerabilidades explotadas" in layout and "Noticias de seguridad" in layout

    def test_unknown_ransomware_omits_badge(self, tmp_path, monkeypatch):
        matches = [{"repo": "tdarr", "service_label": "Tdarr", "cves": [{"cve": "CVE-2026-0401", "product": "Tdarr", "dateAdded": "2026-08-01", "title": "t", "ransomware": "Unknown"}]}]
        self._write_feed(tmp_path, monkeypatch, {"items": [], "stack_matches": matches})
        layout = str(security_tab.render_security_tab())
        assert "CVE-2026-0401" in layout
        assert "Ransomware" not in layout

    def test_osv_section_renders_alongside_kev_matches(self, tmp_path, monkeypatch):
        """T-091: the OSV companion card joins the KEV card without disturbing it."""
        self._write_feed(tmp_path, monkeypatch, {"items": [], "stack_matches": []})
        (tmp_path / "data" / "security" / "osv_stack_latest.json").write_text(
            json.dumps(
                {
                    "generated_at": "2026-09-10T00:00:00+00:00",
                    "services": [
                        {
                            "repo": "n8n-io/n8n",
                            "service_label": "n8n",
                            "advisories": [
                                {
                                    "id": "GHSA-xwx6-jjhv-84p8",
                                    "summary": "RCE",
                                    "severity": "HIGH",
                                    "cvss_score": None,
                                    "severity_source": "database_specific",
                                    "fixed_in": "2.32.1",
                                    "published": "2026-07-22",
                                    "url": "https://osv.dev/vulnerability/GHSA-xwx6-jjhv-84p8",
                                }
                            ],
                        }
                    ],
                    "total_advisories": 1,
                }
            ),
            encoding="utf-8",
        )
        layout = str(security_tab.render_security_tab())
        # OSV companion card + compact list row render in the 🧰 Tu stack area.
        assert "Avisos OSV (≥ alta): 1" in layout
        assert "https://osv.dev/vulnerability/GHSA-xwx6-jjhv-84p8" in layout
        assert "corregido en 2.32.1" in layout
        # The severity badge speaks Spanish too (the band the ETL wrote is "HIGH").
        assert "Badge(children='Alta'" in layout
        # The KEV card is intact: calm KEV state still renders its own message.
        assert "0 CVEs explotados afectan a tu stack" in layout

    def test_legacy_flat_list_renders_calm_stack_card(self, tmp_path, monkeypatch):
        self._write_feed(tmp_path, monkeypatch, [{"source": "cisa_kev", "title": "🔴 CVE-1 — X", "link": "https://nvd/1", "published": "2026-08-26"}])
        layout = str(security_tab.render_security_tab())
        assert "0 CVEs explotados afectan a tu stack" in layout
        assert "CVE-1" in layout


class TestEtlAlertWiring:
    """main() computes matches and hands them to the alert store, which is half of what the run owes."""

    def test_main_computes_matches_and_calls_alert_sync(self, tmp_path, monkeypatch):
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        monkeypatch.setattr(etl, "fetch_security_feed", lambda missing=None: ([_kev("CVE-2026-0500", "n8n")], True))  # the merged entries, and KEV was read
        calls: list[list[dict]] = []
        monkeypatch.setattr(etl, "sync_stack_cve_rules", lambda matches: calls.append(matches) or {"created": 1, "updated": 0, "unchanged": 0, "resolved": 0})
        etl.main()

        payload = json.loads((tmp_path / "data" / "security" / "security_latest.json").read_text(encoding="utf-8"))
        assert payload["stack_matches"][0]["repo"] == "n8n-io/n8n"
        assert calls and calls[0][0]["repo"] == "n8n-io/n8n"

    def test_alert_store_failure_fails_the_run_and_keeps_the_previous_feeds(self, tmp_path, monkeypatch, caplog):
        """A store that cannot be written ends the run before a feed is saved, and the error is the caller's (T-386).

        It used to log the failure and end with exit 0, the feeds of the run saved as if nothing were missing.
        """
        monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
        monkeypatch.setattr(etl, "fetch_security_feed", lambda missing=None: ([_kev("CVE-2026-0501", "jellyfin")], True))
        envelope = tmp_path / "data" / "security" / "security_latest.json"
        envelope.parent.mkdir(parents=True)
        envelope.write_bytes(b'{"items": [{"title": "yesterday"}]}')

        def refusing(_matches):
            raise rules_store.RulesStoreWriteError("The alert-rule store could not be written (OSError)")

        monkeypatch.setattr(etl, "sync_stack_cve_rules", refusing)

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(rules_store.RulesStoreWriteError):
            etl.main()

        assert envelope.read_bytes() == b'{"items": [{"title": "yesterday"}]}'  # the previous feeds as they were
        assert "the stack-CVE alert rules were not synced (RulesStoreWriteError)" in caplog.text

    def test_kev_records_carry_matcher_fields(self, monkeypatch):
        class _FakeResponse:
            def __init__(self, payload):
                self._payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self._payload

        kev_json = {"cveID": "CVE-2026-0502", "product": "n8n", "vendor": "n8n-io", "dateAdded": "2026-08-30", "description": "RCE", "knownRansomwareCampaignUse": "Known"}
        monkeypatch.setattr(etl.requests, "get", lambda *a, **kw: _FakeResponse({"vulnerabilities": [kev_json]}))
        records = etl.fetch_kev()
        assert records[0]["cve"] == "CVE-2026-0502" and records[0]["product"] == "n8n" and records[0]["vendor"] == "n8n-io"
        assert match_stack_to_kev(records)[0]["repo"] == "n8n-io/n8n"


class TestTabKevSummary:
    """The «Resumen» of a KEV entry in the feed table, in the dashboard's language (T-294)."""

    def test_the_tail_is_spanish_and_the_record_is_left_alone(self):
        entry = _kev("CVE-2026-0600", "Widget", ransomware="Unknown", vendor="Acme")

        assert security_tab._kev_summary_es(entry) == ("RCE — fabricante: Acme · uso ransomware: Desconocido", "RCE — fabricante: Acme · uso ransomware: Desconocido")
        assert entry["summary"] == "RCE — vendor: Acme · ransomware use: Unknown"  # the API serves the ETL's data as it is

    def test_a_long_description_gives_way_and_the_whole_line_goes_in_the_tooltip(self):
        entry = _kev("CVE-2026-0601", "Widget")
        entry["summary"] = f"{'word ' * 60}— vendor: Acme · ransomware use: Known"

        shown, whole = security_tab._kev_summary_es(entry)
        assert shown.endswith("… — fabricante: Acme · uso ransomware: Conocido") and len(shown) <= security_tab.SUMMARY_CHARS
        assert whole.startswith("word word") and whole.endswith("— fabricante: Acme · uso ransomware: Conocido")
        assert "vendor" not in shown and "ransomware use" not in shown

    def test_an_entry_without_fields_keeps_its_description(self):
        assert security_tab._kev_summary_es({"summary": "RCE — vendor:  · ransomware use: "}) == ("RCE", "RCE")
        assert security_tab._kev_summary_es({"summary": "RCE"}) == ("RCE", "RCE")
        assert security_tab._kev_summary_es({}) == ("", "")

    def test_the_table_says_it_and_the_api_data_does_not_change(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data" / "security"
        data_dir.mkdir(parents=True)
        entry = _kev("CVE-2026-0602", "Widget", ransomware="Unknown")
        news = {"source": "thehackernews", "title": "News", "link": "https://example.test/n", "published": "2026-08-26", "summary": "A breach " * 40}
        (data_dir / "security_latest.json").write_text(json.dumps({"items": [entry, news], "stack_matches": []}), encoding="utf-8")
        monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))

        layout = str(security_tab.render_security_tab())

        assert "RCE — fabricante: Acme · uso ransomware: Desconocido" in layout
        assert "vendor: Acme" not in layout and "ransomware use" not in layout
        assert json.loads((data_dir / "security_latest.json").read_text(encoding="utf-8"))["items"][0] == entry
        cell = security_tab._feed_summary_cell(news)
        assert cell.children == ("A breach " * 40)[: security_tab.SUMMARY_CHARS] and getattr(cell, "title", None) is None
