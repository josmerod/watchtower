"""The name a table shows for a ``source`` that is a key.

Most readers under ``src/etl/news`` give their entries a ``source`` that is a key rather than a name: ``arstechnica``,
``techcrunch_main``, ``kagi_ai``. One that reads several feeds into one file prefixes the key of the feed (``cloud_`` and
the key of the feed, and one of those keys is misspelt). The key is data, which the search, the CSV export, the search
service and the API read as it is (T-398), so it stays. Only what a column shows changes, and only here.

The names come from the registries of ``src/services/data_loader.py`` where the key is one of theirs, and else from the feed
itself: the site, and its section where one publisher has several feeds. A key with no entry shows as it comes.
``Tests/unit/test_source_names.py`` reads every reader behind the News tab and fails when one writes a key that has no name
here and is not listed there as deliberately unnamed. A tab that shows a ``source`` of its own reads the names here.
"""

SOURCE_NAMES: dict[str, str] = {
    # A file per source, and the key is the key of the registry: the name is the registry's.
    "arstechnica": "Ars Technica",
    "futuretools": "FutureTools",
    "google_ai_blog": "Google AI Blog",
    "kagi_ai": "Kagi AI",
    "kagi_business": "Kagi Business",
    "kagi_europe": "Kagi Europe",
    "kagi_gaming": "Kagi Gaming",
    "kagi_science": "Kagi Science",
    "kagi_spain": "Kagi Spain",
    "microsiervos": "Microsiervos",
    # One reader, several feeds: the publisher and its section.
    "techcrunch_main": "TechCrunch",
    "techcrunch_startups": "TechCrunch Startups",
    "techcrunch_enterprise": "TechCrunch Enterprise",
    "techcrunch_funding": "TechCrunch Funding",
    "techcrunch_apps": "TechCrunch Apps",
    "techcrunch_ai": "TechCrunch AI",
    "venturebeat_main": "VentureBeat",
    "venturebeat_ai": "VentureBeat AI",
    "venturebeat_enterprise": "VentureBeat Enterprise",
    "venturebeat_gaming": "VentureBeat Gaming",
    "venturebeat_security": "VentureBeat Security",
    "venturebeat_mobile": "VentureBeat Mobile",
    # One file for several sites, each with a key of its own: the site.
    "cloud_aws_whats_new": "AWS What's New",
    "cloud_cncc_blog": "CNCF Blog",
    "cloud_github_blog": "GitHub Blog",
    "valencia_20minutos_cv": "20minutos CV",
    "valencia_metro_valencia": "Metro VLC",
    "spanish_tech_xataka": "Xataka",
    "spanish_tech_hipertextual": "Hipertextual",
    "spanish_tech_genbeta": "Genbeta",
    "spanish_tech_wwwhatsnew": "WWWhat's new",
    "tldr.tech/tech": "TLDR Tech",
    "tldr.tech/ai": "TLDR AI",
    "tldr.tech/data": "TLDR Data",
    "general": "Meneame General",
    "tecnologia": "Meneame Tech",
    "kdnuggets.com": "KDnuggets",
}


def source_name(source: str) -> str:
    """The display name of a raw ``source`` key, or the key itself when no name is known for it."""
    return SOURCE_NAMES.get(source, source)
