"""National Vulnerability Database (NVD) ETL.

Monitors real-time CVEs and cybersecurity threats via NVD REST API 2.0.

A 429 is asked again by this ETL itself (T-434): the session of ``proxy_manager`` no longer retries one on its own.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests

from src.etl.base import BaseETL
from src.etl.proxy_manager import ProxyManager
from src.exceptions.base import error_text
from src.exceptions.etl import LoadError
from src.utils.datetime_utils import utc_now
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

CVES_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
PAGE = 50  # NVD's resultsPerPage: one page of the newest CVEs per run
WINDOW_DAYS = 3  # long enough to hold a page after a quiet weekend, short enough for its last page to be recent
# A 429 is asked again here, as the session's transport did by itself until T-434 (``get_session(retries=5, backoff_factor=2.0)``):
# six attempts, and between them the backoff of urllib3 with a factor of two, 0, 4, 8, 16 and 32 s. ``Retry-After`` was never read,
# and is not: the same behaviour, moved where it can be read. Without a key the API allows five requests per thirty seconds.
RATE_LIMIT_ATTEMPTS = 6
RATE_LIMIT_BACKOFF_FACTOR = 2.0


def rate_limit_wait(attempt: int) -> float:
    """The seconds to wait after the ``attempt``-th answer of 429 in a row: none after the first, then four seconds that doubles.

    The backoff of urllib3: no wait before the second attempt, and ``RATE_LIMIT_BACKOFF_FACTOR * 2 ** (attempt - 1)`` before each one after.
    """
    return 0.0 if attempt < 2 else RATE_LIMIT_BACKOFF_FACTOR * 2 ** (attempt - 1)


def cves_endpoint(now: datetime) -> str:
    """The first page of the CVEs published in the ``WINDOW_DAYS`` before ``now`` (UTC), marks to the second.

    NVD answers a date window in publication order, oldest first. With a 90-day window the first page held
    the 50 oldest CVEs of the window, every one of them older than the 90-day cutoff of ``extract``, so the
    run kept nothing (T-258): a short window, and its last page when it holds more than one.
    """
    since = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.000")
    end = now.strftime("%Y-%m-%dT%H:%M:%S.000")
    return f"{CVES_URL}?resultsPerPage={PAGE}&pubStartDate={since}&pubEndDate={end}"


class NVDEtl(BaseETL):
    """NVD ETL for tracking cybersecurity threats and CVEs."""

    def __init__(self, **kwargs):
        """Initialize NVD CVE ETL."""
        super().__init__(
            name="nvd_cve",
            description="Tracks real-time cybersecurity threats and CVEs",
            **kwargs,
        )
        self.logger = get_logger("src.etl.intelligence.nvd_cve_etl")
        # NVD 2.0: the most recent published CVEs, by publication date
        self.endpoints = {"cves": cves_endpoint(datetime.now(UTC))}
        self.proxy_manager = ProxyManager()

    def _get_through_a_rate_limit(self, session: requests.Session, url: str, headers: dict[str, str]) -> requests.Response:
        """GET ``url``, asking again through a 429 as the session's transport did by itself until T-434.

        Six attempts: none waiting after the first answer, then 4, 8, 16 and 32 s (``RATE_LIMIT_ATTEMPTS``, ``rate_limit_wait``).
        ``Retry-After`` is not read, as the transport did not. The answer that ends the loop, a 429 on the sixth attempt included, is
        returned for the caller to read its status. A line says each wait, with the attempt and the seconds, and never the address (T-410).
        """
        for attempt in range(1, RATE_LIMIT_ATTEMPTS):
            res = session.get(url, headers=headers, timeout=30)
            if res.status_code != 429:
                return res
            wait = rate_limit_wait(attempt)
            self.logger.warning("NVD answered 429 (attempt %s/%s): asking again in %.0f s", attempt, RATE_LIMIT_ATTEMPTS, wait)
            if wait:
                time.sleep(wait)
        return session.get(url, headers=headers, timeout=30)

    def extract(self) -> list[dict[str, Any]]:
        """Extract data from NVD REST API."""
        self.logger.info("Extracting data from NVD API")
        extracted_data = []

        try:
            session = self.proxy_manager.get_session(retries=5, backoff_factor=2.0)  # the transport's retries stay for a broken connection and a 5xx; a 429 is asked again below
            headers = {"User-Agent": "WatchtowerBot/1.0 (Threat Intel Monitor)"}

            # NVD 2.0 supports optional API key for higher rate limits.
            # Set NVD_API_KEY env var to increase from 5 to 50 req/30s.
            api_key = os.environ.get("NVD_API_KEY")
            if api_key:
                headers["apiKey"] = api_key

            res = self._get_through_a_rate_limit(session, self.endpoints["cves"], headers)

            if res.status_code == 404:
                # A failed request like any other error status: raise_for_status() below raises it, and the run fails
                self.logger.warning("NVD API returned 404 — service may be temporarily unavailable.")

            res.raise_for_status()

            payload = res.json()

            # The window holds more than a page: its newest CVEs are in the last one.
            total = int(payload.get("totalResults") or 0)
            if total > PAGE:
                res = self._get_through_a_rate_limit(session, f"{self.endpoints['cves']}&startIndex={total - PAGE}", headers)
                res.raise_for_status()
                payload = res.json()

            vulnerabilities = payload.get("vulnerabilities", [])
            vulnerabilities.sort(
                key=lambda item: item.get("cve", {}).get("published", ""),
                reverse=True,
            )

            # Filter out historical CVEs — only keep items published in the last 90 days.
            # This guards against NVD returning unexpected results when date filters fail.
            cutoff = (datetime.now(UTC) - timedelta(days=90)).isoformat()
            recent_vulns = []
            for v in vulnerabilities:
                cve = v.get("cve", {})
                pub = cve.get("published", "")
                if pub and pub >= cutoff:
                    recent_vulns.append(cve)
                else:
                    self.logger.debug(f"Skipping historical CVE: {cve.get('id', '?')} (published {pub})")

            if not recent_vulns and vulnerabilities:
                self.logger.warning(f"NVD returned {len(vulnerabilities)} CVEs but none are from the last 90 days. The API date filter may be failing. Check NVD API status.")

            for cve_data in recent_vulns:
                cve_data["data_type"] = "cve"
                extracted_data.append(cve_data)

            self.metrics.records_extracted += len(recent_vulns)

        except Exception as e:  # broad by design: proxied session fetch via proxy_manager infra + NVD API
            self.logger.error(f"Extraction failed: {error_text(e)}")  # the class and the status: the message of a request error repeats the address (T-410)
            self.metrics.records_failed += 1
            # Re-raised for BaseETL.run() to retry and to fail the run in this cycle: returned as an empty list,
            # a failed request counted as an empty run (T-214) and only the third cycle in a row failed
            raise

        return extracted_data

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Transform NVD API CVE data.

        A CVE that NVD marks ``Rejected`` (withdrawn, or disputed by its vendor) is dropped here: it is not a
        vulnerability in force, and «Últimos CVE» would show it like any other (T-269).
        """
        self.logger.info(f"Transforming {len(data)} NVD CVE records")
        transformed = []
        for record in data:
            if record.get("vulnStatus") == "Rejected":
                self.logger.debug(f"Skipping a rejected CVE: {record.get('id', '?')}")
                continue
            try:
                # Extract Description
                description = "No description available."
                for desc in record.get("descriptions", []):
                    if desc.get("lang") == "en":
                        description = desc.get("value")
                        break

                # Extract Metrics / CVSS
                cvss_score = 0.0
                severity = "UNKNOWN"
                metrics = record.get("metrics", {})

                # Check CVSS v3.1 first, then v3.0, then v2
                cvss_data = None
                if "cvssMetricV31" in metrics:
                    cvss_data = metrics["cvssMetricV31"][0].get("cvssData", {})
                    severity = metrics["cvssMetricV31"][0].get("baseSeverity", "UNKNOWN")
                elif "cvssMetricV30" in metrics:
                    cvss_data = metrics["cvssMetricV30"][0].get("cvssData", {})
                    severity = metrics["cvssMetricV30"][0].get("baseSeverity", "UNKNOWN")
                elif "cvssMetricV2" in metrics:
                    cvss_data = metrics["cvssMetricV2"][0].get("cvssData", {})
                    severity = metrics["cvssMetricV2"][0].get("baseSeverity", "UNKNOWN")

                if cvss_data:
                    cvss_score = cvss_data.get("baseScore", 0.0)

                # NVD specific fields alongside generic Intel Dashboard fields
                cve_id = record.get("id", "Unknown CVE")
                transformed.append(
                    {
                        "id": cve_id,
                        "title": f"[{severity}] {cve_id}: CVSS {cvss_score}",
                        "published": record.get("published"),
                        "lastModified": record.get("lastModified"),
                        "vulnStatus": record.get("vulnStatus"),
                        "description": description,
                        "cvss_score": cvss_score,
                        "severity": severity,
                        "data_type": "cve",
                        # Standard Intel Dashboard Fields
                        "content_type": "CVE",
                        "url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
                        "region": "Global",
                    }
                )
                self.metrics.records_transformed += 1
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                self.logger.error(f"Transform failed for CVE {record.get('id')}: {e}")
                self.metrics.records_failed += 1

        return transformed

    def load(self, data: list[dict[str, Any]]) -> None:
        """Load NVD CVE data to output directory."""
        if not data:
            self.logger.info("No NVD CVE data to load.")
            return

        timestamp = utc_now().strftime("%Y%m%d_%H%M%S")
        output_file = self.output_dir / f"nvd_cve_{timestamp}.json"
        latest_file = self.output_dir / "nvd_cve_latest.json"

        try:
            write_json_whole(output_file, data, default=str)
            write_json_whole(latest_file, data, default=str)

            self.metrics.records_loaded = len(data)
            self.logger.info(f"Successfully saved {len(data)} records to {latest_file}")

        except OSError as e:
            self.logger.error(f"Failed to save info to {output_file}: {e}")
            raise LoadError(f"Failed to save data: {e}", destination=str(output_file), destination_type="file") from e
        except Exception as e:  # broad by design: save fallback after OSError (mixed json/serialization ops)
            raise LoadError(f"Unexpected error: {e}", destination=str(output_file), destination_type="file") from e


if __name__ == "__main__":
    etl = NVDEtl()
    etl.run()
