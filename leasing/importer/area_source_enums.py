"""Observed source values reported on 2026-12-18.

The source is externally maintained and may contain other values.
Do not use as validation in our code.
"""

from enum import StrEnum


class PlanUnitSourceType(StrEnum):
    """Values observed in kaava.kaavayksikot_alueet.tyyppi."""

    PENDING_DIVISION_OR_CHANGE_IN_PLAN = "Vir.tjako tai -muutos (kaava)"
    PENDING_CHANGE_BY_LANDOWNER = "Vir.tj-muutos (maanomistaja)"
    PLOT_REGISTER_PLOT = "Tonttirekisteritontti"
    APPROVED_DIVISION_PLOT = "Hyv. tonttijaon muk. tontti"
    REGISTERED_PUBLIC_AREA = "Rekist. yleinen alue"
    INDICATIVE_PLAN_PLOT = "Ohjeellinen kaavatontti"
    FORMATION_LIST_PLOT = "Muod.luettelotontti"
    NON_BLOCK_AREA_UNIT = "Muu kuin korttelialueen yks"


class PlanUnitSourceState(StrEnum):
    """Values observed in kaava.kaavayksikot_alueet.luokka."""

    PENDING = "Vireillä"
    EFFECTIVE = "Voimassa"
    REPEALED = "Kumottu"


class PlotDivisionSourceType(StrEnum):
    """Values observed in kaava.tonttijako_alueet.laji_selite."""

    DIVISION_AND_CHANGE_IN_PLAN = "Tonttijako ja tonttijaon muutos asemakaavassa"
    DIVISION_AND_CHANGE = "Tonttijako ja tonttijaon muutos"
    DEVIATING_FROM_INDICATIVE_DIVISION = (
        "Ohjeellisesta tonttijaosta poikkeava tonttijako"
    )
    EMPTY = ""
    CHANGE = "Tonttijaon muutos"
    DIVISION = "Tonttijako"


class PlotDivisionSourceState(StrEnum):
    """Values observed in kaava.tonttijako_alueet.vaihe_selite."""

    PENDING = "vireillä"
    EFFECTIVE = "voimassa"
    PARTIALLY_REPEALED = "kumottu osittain"
