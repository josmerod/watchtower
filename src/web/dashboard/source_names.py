"""The name a table shows for a ``source`` that is a key.

Most readers under ``src/etl`` give their entries a ``source`` that is a key rather than a name: ``arstechnica``,
``techcrunch_main``, ``kagi_ai``, ``audible_releases_etl``, ``lobsters``. One that reads several feeds into one file
prefixes the key of the feed (``cloud_`` and the key of the feed, and one of those keys is misspelt). The key is data,
which the search, the CSV export, the search service and the API read as it is (T-398), so it stays. Only what a column
or a card shows changes, and only here.

Four tabs show a ``source``: the News tab in its Fuente column, Shopping + Scavenging on the card of each entry, the
Knowledge Garden in its Fuente and Sitio columns and in its list of saved items, and the Tech Radar on the records its
star saves, which the list of the garden then shows too. The Feeds tab shows what its records say of their origin
(``feeds_tab._display_source``), through this map as well: an episode names its program, and the program is a key.

The names come from the registry of the tab where the key is one of its sources (the registries of ``src/services/data_loader.py``
behind the News tab and the Knowledge Garden, ``RADAR_SOURCES`` of the Tech Radar and ``SCAVENGING_SOURCES`` of Shopping +
Scavenging), and else from the feed itself: the site, and its section where one publisher has several feeds. A key with no
entry shows as it comes. ``Tests/unit/test_source_names.py`` reads every reader behind those four tabs and fails when one
writes a key that has no name here and is not listed there as deliberately unnamed.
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
    # The Knowledge Garden. Lobsters, Dev.to and LessWrong write the key of their registry: the name is the registry's.
    # Open Source Projects writes the host of its site in a field of its model: the registry's name too, the one an entry
    # that carried no source gets.
    "lobsters": "Lobsters",
    "dev.to": "Dev.to",
    "lesswrong": "LessWrong",
    "opensourceprojects.dev": "Open Source Projects",
    # The Tech Radar keeps the source on the records its star saves. A key that is a source of the radar takes the name the
    # radar gives it (the label of RADAR_SOURCES without its icon); the others are the name of their site.
    "azure_blog": "Azure Blog",
    "verge_ai": "The Verge AI",
    "ollama_library": "Ollama",
    "selfhosted": "Self-Hosted",
    "linuxserver": "LinuxServer.io",
    "unraid_forums": "Unraid Announcements",
    "lemmy": "Lemmy",
    "infoq.com": "InfoQ",
    "thenewstack.io": "The New Stack",
    "phoronix": "Phoronix",
    "servethehome": "ServeTheHome",
    "changelog.com": "Changelog",
    "github_trending": "GH Trending",
    "producthunt": "Product Hunt",
    "hn_frontpage": "Hacker News",
    "wired": "Wired",
    "mit_techreview": "MIT Tech Review",
    "xataka": "Xataka",
    # Shopping + Scavenging: the name is the label of the subtab the entry is shown in, except ``ipt``, the key the
    # aggregator gives the listing of its config, which takes the name of the site.
    "abtorrents": "ABTorrents",
    "audible_releases_etl": "Audible",
    "gumroad_scraper": "Gumroad free",
    "ipt": "IPTorrents",
    "lifetimo": "Lifetimo",
    "viajeros_piratas": "Viajeros piratas",
    "humble.dadand.dev": "Humble books",
    "uneed.best": "Uneed",
    # The Feeds tab. One reader, seventeen feeds: the key is the reader's identifier of the program (``PODCAST_FEEDS`` of
    # ``news_get_podcasts.py``); the name is the channel's own title, read from each feed on 2026-12-06 (T-411). Up to its
    # tagline or its former name where it carries one, and whole when the name is the identifier itself (Syntax).
    "Syntax": "Syntax - Tasty Web Development Treats",
    "SoftwareEngineeringDaily": "Software Engineering Daily",
    "Changelog": "The Changelog",
    "TalkPython": "Talk Python To Me",
    "RealPython": "The Real Python Podcast",
    "PythonBites": "Python Bytes",
    "AWSPodcast": "AWS Podcast",
    "TheCloudPod": "The Cloud Pod",
    "TheLastWeekInAWS": "Last Week in AWS",
    "TheNewStack": "The New Stack Podcast",
    "ThePragmaticEngineer": "The Pragmatic Engineer",
    "ThisWeekInAI": "The TWIML AI Podcast",
    "PracticalAI": "Practical AI",
    "MLOpsCommunity": "Agentic Conversations",
    "IHaveADHD": "I Have ADHD",
    "ADHDExperts": "ADHD Experts Podcast",
    "LexFridman": "Lex Fridman Podcast",
}


def source_name(source: str) -> str:
    """The display name of a raw ``source`` key, or the key itself when no name is known for it."""
    return SOURCE_NAMES.get(source, source)
