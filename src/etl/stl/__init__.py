"""STL trackers: printable models of Printables and MakerWorld (T-152).

One module per site — ``printables_etl`` reads the GraphQL endpoint of
Printables with a plain client, ``makerworld_etl`` reads the listing pages of
MakerWorld in a headless browser — each handing its models to ``common``,
which stores one file per listing under ``data/stl/``. Feeds the "Impresión
3D" subtab of Knowledge Garden.
"""
