"""Package Registry ETL using BaseETL pattern.

Part of Phase 1 ETL implementation for package registry analytics.
Supports: npm, PyPI, crates.io, RubyGems, NuGet, Go Packages.

Author: Phase 1 Implementation Team
Version: 1.0.0
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from src.etl.base import BaseETL
from src.etl.previous_file import read_previous
from src.exceptions.base import error_frames, error_text
from src.models.package_registry import (
    PackageMetricsModel,
    PackageModel,
    PackageRegistry,
    PackageTrendDirection,
)
from src.utils.datetime_utils import utc_now
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

# The packages PyPI is asked for, by their names (T-469). Its JSON API answers one package by its name and has no search
# without a key, and the keywords were asked for as if each were a package: seven answered, one with a homonym. These are
# packages that exist and mean what the keywords look for in npm and in crates.io. Each answered 200 on 2026-12-07 (one
# HEAD per name, 1.5 s apart). ``django``, ``flask``, ``tensorflow`` and ``requests`` are four of the keywords' own.
PYPI_PACKAGES: tuple[str, ...] = ("django", "fastapi", "flask", "httpx", "pydantic", "requests", "rich", "tensorflow")


class PackageRegistryETL(BaseETL[dict[str, Any], PackageModel]):
    """ETL for Package Registries.

    Supports multiple package registries:
    - npm: https://www.npmjs.com/ (JavaScript/Node.js)
    - PyPI: https://pypi.org/ (Python)
    - crates.io: https://crates.io/ (Rust)
    - RubyGems: https://rubygems.org/ (Ruby)
    - NuGet: https://www.nuget.org/ (.NET)
    - Go: https://pkg.go.dev/ (Go)

    Each registry provides different metrics about package popularity,
    downloads, and quality.
    """

    def __init__(
        self,
        registries: list[str] | None = None,
        keywords: list[str] | None = None,
        max_packages_per_registry: int = 100,
        pypi_packages: list[str] | None = None,
        **kwargs,
    ):
        """Initialize Package Registry ETL.

        Args:
            registries: Registries to fetch (defaults to all)
            keywords: Keywords to search for, in npm and in crates.io
            max_packages_per_registry: Max packages per registry
            pypi_packages: The packages PyPI is asked for by name (``PYPI_PACKAGES`` by default; T-469)
            **kwargs: Additional BaseETL arguments
        """
        super().__init__(
            name="package_registry",
            description="Package Registry ETL for multiple platforms",
            **kwargs,
        )

        # Supported registries
        self.registries = registries or ["npm", "pypi", "crates_io"]

        # Keywords to search
        self.keywords = keywords or [
            "react",
            "vue",
            "django",
            "flask",
            "tensorflow",
            "requests",
            "express",
            "lodash",
        ]

        self.max_packages_per_registry = max_packages_per_registry

        # PyPI is asked for packages by their names (T-469)
        self.pypi_packages = pypi_packages or list(PYPI_PACKAGES)

        # Registry URLs
        self.registry_urls = {
            "npm": "https://registry.npmjs.org",
            "pypi": "https://pypi.org/pypi",
            "crates_io": "https://crates.io/api/v1",
            "rubygems": "https://rubygems.org/api/v1",
            "nuget": "https://api.nuget.org/v3",
            "go": "https://pkg.go.dev",
        }

        # Metrics
        self.api_metrics = PackageMetricsModel()

    def extract(self) -> list[dict[str, Any]]:
        """Extract packages from registries.

        Returns:
            List of raw package dictionaries.
        """
        self.logger.info(f"Starting extraction for {len(self.registries)} registries")

        all_packages = []

        # Extract from each registry
        for registry in self.registries:
            try:
                packages = self._fetch_registry(registry)
                all_packages.extend(packages)
                self.logger.info(f"Fetched {len(packages)} packages from {registry}")
            except Exception as e:
                self.logger.error(f"Failed to fetch from '{registry}': {error_text(e)}")  # the class and the status: the message of a request error repeats the address (T-410)
                self.metrics.add_error_detail(
                    error_message=f"Registry failed: {registry}",
                    error_type=type(e).__name__,
                    context={"registry": registry},
                )

        self.logger.info(f"Extraction complete: {len(all_packages)} total packages")
        self.api_metrics.total_packages_discovered = len(all_packages)

        return all_packages

    def _fetch_registry(self, registry: str) -> list[dict[str, Any]]:
        """Fetch packages from a specific registry.

        Args:
            registry: Registry name

        Returns:
            List of package dictionaries.
        """
        if registry == "npm":
            return self._fetch_npm()
        elif registry == "pypi":
            return self._fetch_pypi()
        elif registry == "crates_io":
            return self._fetch_crates_io()
        else:
            self.logger.warning(f"Unknown registry: {registry}")
            return []

    def _fetch_npm(self) -> list[dict[str, Any]]:
        """Fetch packages from npm's public search API."""
        packages: dict[str, dict[str, Any]] = {}
        per_keyword = max(1, min(10, self.max_packages_per_registry // max(1, len(self.keywords))))
        for keyword in self.keywords:
            response = self.http_session.get(
                "https://registry.npmjs.org/-/v1/search",
                params={"text": keyword, "size": per_keyword, "popularity": 1.0, "quality": 0.5, "maintenance": 0.5},
                timeout=30,
            )
            response.raise_for_status()
            for result in response.json().get("objects", []):
                package = result.get("package") or {}
                name = package.get("name")
                if not name or name in packages:
                    continue
                links = package.get("links") or {}
                publisher = package.get("publisher") or {}
                packages[name] = {
                    "package_id": f"npm_{name}",
                    "name": name,
                    "registry": "npm",
                    "url": links.get("npm") or f"https://www.npmjs.com/package/{name}",
                    "description": package.get("description"),
                    "version": package.get("version"),
                    "author_name": publisher.get("username") or publisher.get("email"),
                    "keywords": package.get("keywords") or [],
                    "language": "JavaScript",
                    "license": package.get("license"),
                    "repository_url": links.get("repository"),
                    "homepage_url": links.get("homepage"),
                    "popularity_score": (result.get("score") or {}).get("detail", {}).get("popularity"),
                    "quality_score": (result.get("score") or {}).get("detail", {}).get("quality"),
                    "published_at": package.get("date"),
                }
        return list(packages.values())[: self.max_packages_per_registry]

    def _fetch_pypi(self) -> list[dict[str, Any]]:
        """Fetch the packages of the list from PyPI's JSON API, one request each (T-469)."""
        packages = []
        for name in self.pypi_packages[: self.max_packages_per_registry]:
            response = self.http_session.get(f"https://pypi.org/pypi/{name}/json", timeout=30)
            if response.status_code == 404:
                # Said, where the old branch was silent: the run goes on with the other names.
                self.logger.warning(f"PyPI has no package named {name}: it is left out of this run")
                continue
            response.raise_for_status()
            data = response.json()
            info = data.get("info") or {}
            if not info.get("name"):
                continue
            releases = data.get("releases") or {}
            version = info.get("version")
            release_files = releases.get(version, []) if version else []
            published_at = release_files[0].get("upload_time_iso_8601") if release_files else None
            packages.append(
                {
                    "package_id": f"pypi_{info['name']}",
                    "name": info["name"],
                    "registry": "pypi",
                    "url": info.get("package_url") or f"https://pypi.org/project/{info['name']}/",
                    "description": info.get("summary"),
                    "version": version,
                    "versions_count": len(releases),
                    "author_name": info.get("author"),
                    "author_email": info.get("author_email"),
                    "keywords": [kw for kw in str(info.get("keywords") or "").replace(",", " ").split() if kw],
                    "language": "Python",
                    "license": info.get("license"),
                    "repository_url": (info.get("project_urls") or {}).get("Source"),
                    "homepage_url": info.get("home_page") or (info.get("project_urls") or {}).get("Homepage"),
                    "published_at": published_at,
                }
            )
        return packages

    def _fetch_crates_io(self) -> list[dict[str, Any]]:
        """Fetch crates from crates.io's public API."""
        crates: dict[str, dict[str, Any]] = {}
        per_keyword = max(1, min(10, self.max_packages_per_registry // max(1, len(self.keywords))))
        headers = {"User-Agent": "WatchtowerBot/1.0 (package registry monitor)"}
        for keyword in self.keywords:
            response = self.http_session.get(
                "https://crates.io/api/v1/crates",
                params={"q": keyword, "sort": "downloads", "per_page": per_keyword},
                headers=headers,
                timeout=30,
            )
            response.raise_for_status()
            for crate in response.json().get("crates", []):
                name = crate.get("id") or crate.get("name")
                if not name or name in crates:
                    continue
                crates[name] = {
                    "package_id": f"crates_{name}",
                    "name": name,
                    "registry": "crates_io",
                    "url": f"https://crates.io/crates/{name}",
                    "description": crate.get("description"),
                    "version": crate.get("max_version"),
                    "downloads_total": crate.get("downloads") or 0,
                    "downloads_recent": crate.get("recent_downloads"),
                    "keywords": crate.get("keywords") or [],
                    "language": "Rust",
                    "repository_url": crate.get("repository"),
                    "homepage_url": crate.get("homepage"),
                    "created_at": crate.get("created_at"),
                    "updated_at": crate.get("updated_at"),
                }
        return list(crates.values())[: self.max_packages_per_registry]

    def transform(self, raw_data: list[dict[str, Any]]) -> list[PackageModel]:
        """Transform raw package data to models.

        Args:
            raw_data: List of raw package dictionaries

        Returns:
            List of PackageModel instances.
        """
        transformed = []

        for raw_package in raw_data:
            try:
                model = self._transform_package(raw_package)
                if model:
                    transformed.append(model)
                    self.api_metrics.new_packages_this_run += 1
            except Exception as e:
                self.logger.warning(f"Failed to transform package: {e}")
                self.metrics.records_failed += 1

        # Update metrics
        for package in transformed:
            reg = package.registry.value if isinstance(package.registry, PackageRegistry) else str(package.registry)
            self.api_metrics.registry_distribution[reg] = self.api_metrics.registry_distribution.get(reg, 0) + 1

            if package.language:
                self.api_metrics.language_distribution[package.language] = self.api_metrics.language_distribution.get(package.language, 0) + 1

            self.api_metrics.total_downloads += package.downloads_total
            if package.downloads_weekly and package.downloads_weekly > 1000:
                self.api_metrics.popular_packages += 1
            if package.is_trending:
                self.api_metrics.trending_packages += 1
            if package.dependents_count:
                self.api_metrics.total_dependents += package.dependents_count

        if transformed:
            weekly_downloads = [p.downloads_weekly for p in transformed if p.downloads_weekly]
            if weekly_downloads:
                self.api_metrics.avg_downloads_weekly = sum(weekly_downloads) / len(weekly_downloads)

            dependencies = [p.dependencies_count for p in transformed]
            if dependencies:
                self.api_metrics.avg_dependencies = sum(dependencies) / len(dependencies)

        self.logger.info(f"Transformed {len(transformed)} packages")
        return transformed

    def _transform_package(self, raw: dict[str, Any]) -> PackageModel | None:
        """Transform single package.

        Args:
            raw: Raw package dictionary

        Returns:
            PackageModel or None if transformation fails.
        """
        package_id = raw.get("package_id")
        name = raw.get("name")

        if not package_id or not name:
            return None

        # Parse registry
        registry_str = raw.get("registry", "npm")
        try:
            registry = PackageRegistry(registry_str)
        except ValueError:
            registry = PackageRegistry.NPM

        # Parse trend direction
        trend_str = raw.get("trend_direction", "unknown")
        try:
            trend_direction = PackageTrendDirection(trend_str.lower())
        except ValueError:
            trend_direction = PackageTrendDirection.UNKNOWN

        return PackageModel(
            package_id=package_id,
            name=name,
            registry=registry,
            url=raw.get("url"),
            description=raw.get("description"),
            readme=raw.get("readme"),
            version=raw.get("version"),
            versions_count=raw.get("versions_count", 0),
            author_name=raw.get("author_name"),
            author_email=raw.get("author_email"),
            maintainers=raw.get("maintainers", []),
            publisher_name=raw.get("publisher_name"),
            publisher_username=raw.get("publisher_username"),
            downloads_total=raw.get("downloads_total", 0),
            downloads_weekly=raw.get("downloads_weekly"),
            downloads_monthly=raw.get("downloads_monthly"),
            stars_count=raw.get("stars_count", 0),
            forks_count=raw.get("forks_count", 0),
            popularity_score=raw.get("popularity_score"),
            quality_score=raw.get("quality_score"),
            trend_direction=trend_direction,
            dependencies_count=raw.get("dependencies_count", 0),
            dev_dependencies_count=raw.get("dev_dependencies_count", 0),
            dependents_count=raw.get("dependents_count"),
            keywords=raw.get("keywords", []),
            topics=raw.get("topics", []),
            language=raw.get("language"),
            license=raw.get("license"),
            repository_url=raw.get("repository_url"),
            repository_stars=raw.get("repository_stars"),
            repository_forks=raw.get("repository_forks"),
            homepage_url=raw.get("homepage_url"),
            created_at=self._parse_date(raw.get("created_at")),
            updated_at=self._parse_date(raw.get("updated_at")),
            published_at=self._parse_date(raw.get("published_at")),
            size_bytes=raw.get("size_bytes"),
            install_size_bytes=raw.get("install_size_bytes"),
            original_id=package_id,
            metadata=raw,
        )

    def _parse_date(self, date_str: str | None) -> datetime | None:
        """Parse date string to datetime.

        Args:
            date_str: Date string

        Returns:
            Datetime or None.
        """
        if not date_str:
            return None
        try:
            if date_str.endswith("Z"):
                date_str = date_str[:-1] + "+00:00"
            return datetime.fromisoformat(date_str)
        except ValueError:
            return None

    def load(self, data: list[PackageModel]) -> None:
        """Load packages to JSON storage.

        The dated copy holds what this run read alone. The latest file holds that too, and then the rows of every registry that
        gave no row in this run as the file held them (``_kept_rows``, T-469): a registry that failed took its rows out of the
        file until a run read it again, and ``/api/v1/expanded``, which reads it, lost them.

        The file of the run before is read first, before anything is written: one that is there and cannot be read whole ends
        the load with its error, and no file of this run appears (T-496).

        Args:
            data: List of PackageModel instances.
        """
        # Convert to dicts
        packages_data = [pkg.model_dump(mode="json") for pkg in data]

        # What the latest file holds of the registries that gave no row is read first: the file is rewritten below (T-469, T-496)
        latest_file = self.output_dir / "packages_latest.json"
        kept = self._kept_rows(packages_data, latest_file)

        # Generate timestamp
        timestamp = utc_now().strftime("%Y%m%d_%H%M%S")

        # Save main file
        main_file = self.output_dir / f"packages_{timestamp}.json"
        write_json_whole(main_file, packages_data)

        # Save latest file: what this run read, and what the file had of the registries that gave no row (T-469)
        write_json_whole(latest_file, [*packages_data, *kept])

        # Save metrics
        metrics_file = self.output_dir / "packages_metrics.json"
        write_json_whole(metrics_file, self.api_metrics.model_dump(mode="json"))

        self.logger.info(f"Saved {len(data)} packages to {main_file.name}")
        self.logger.info(f"Saved latest to {latest_file.name}")
        self.logger.info(f"Saved metrics to {metrics_file.name}")

    def _kept_rows(self, packages_data: list[dict[str, Any]], latest_file: Path) -> list[dict[str, Any]]:
        """The rows ``latest_file`` holds of every registry that gave no row in this run, as they are there (T-469).

        A registry that failed, or that answered without a package, took its rows out of the latest file until a run read it again,
        and the API lost them. Each row of the file whose registry is not among those of ``packages_data`` is kept as it is, so its
        ``scraped_at`` stays the clock of the run that read it: that stamp is what tells a kept row from a read one, and the file
        says nothing else. One warning per registry kept names it and says how many rows were kept: never an address.

        A registry that gave rows has them replace its old ones whole, a package that its answer no longer lists included: the file
        is the last answer of each registry, not the sum of every answer.

        What was read alone decides whether a run fails: ``run()`` calls ``load()`` only with rows, so no kept row saves a run
        that read nothing, and then the file stays as it was.

        A file of the run before that is there and cannot be read whole ends the reading with ``ETLError``: going on would write
        the latest file without the rows of the registries that gave no row, and those rows are nowhere else (T-496). Until
        2026-12-09 such a file gave nothing, with a warning. No file at all is the first run: nothing to keep.

        Args:
            packages_data: The rows of this run, as the files take them.
            latest_file: The file of the previous run, which this run rewrites.

        Returns:
            The rows to keep, in the order of the file.

        Raises:
            ETLError: The file of the run before is there and cannot be read whole.
        """
        read = {row.get("registry") for row in packages_data}
        previous = read_previous(latest_file, what="list of rows", shape=list, each=dict, logger=self.logger, etl_name=self.name, phase="load")
        if previous is None:
            return []  # the first run: nothing to keep
        kept = [row for row in previous if isinstance(row.get("registry"), str) and row["registry"] not in read]
        for registry in dict.fromkeys(row["registry"] for row in kept):
            count = sum(row["registry"] == registry for row in kept)
            self.logger.warning(f"Kept {count} row{'' if count == 1 else 's'} of {registry} from the previous file: the registry gave no row in this run")
        return kept


def main():
    """Main entry point for Package Registry ETL."""
    # Named by its path: run by its own file, ``__name__`` is "__main__" (T-388, T-469).
    logger = get_logger("src.etl.expanded.package_registry_etl")
    logger.info("Starting Package Registry ETL")

    try:
        etl = PackageRegistryETL()
        metrics = etl.run()

        logger.info("ETL completed successfully")
        logger.info(f"Records extracted: {metrics.records_extracted}")
        logger.info(f"Records transformed: {metrics.records_transformed}")
        logger.info(f"Records loaded: {metrics.records_loaded}")
        logger.info(f"Errors: {metrics.error_count}")
        logger.info(f"Duration: {metrics.duration_seconds:.2f}s")

    except Exception as e:
        # The frames of the error instead of a traceback (``exc_info``): a traceback prints the message of every error of the
        # chain, and the one of a failed request repeats the address and its key (T-410).
        logger.error(f"ETL failed: {error_text(e)}\n{error_frames(e)}")
        raise


if __name__ == "__main__":
    main()
