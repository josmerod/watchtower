"""Spanish Public Aid ETLs: one per portal (T-142), plus the shared BaseETL plumbing they build on."""

from .bdns_concesiones_etl import BdnsConcesionesETL
from .bdns_convocatorias_etl import BdnsConvocatoriasETL
from .burjassot_ayudas_etl import BurjassotAyudasETL
from .godella_ayudas_etl import GodellaAyudasETL
from .gva_convocatorias_etl import GvaConvocatoriasETL
from .gva_subvenciones_etl import GvaSubvencionesETL
from .spanish_public_aid_etl import LaboraAidsETL
from .valencia_ayudas_etl import ValenciaAyudasETL

__all__ = [
    "BdnsConcesionesETL",
    "BdnsConvocatoriasETL",
    "BurjassotAyudasETL",
    "GodellaAyudasETL",
    "GvaConvocatoriasETL",
    "GvaSubvencionesETL",
    "LaboraAidsETL",
    "ValenciaAyudasETL",
]
