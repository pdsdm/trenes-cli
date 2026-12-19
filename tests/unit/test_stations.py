import pytest

from trenes.core.errors import UsageError
from trenes.core.stations import ouigo_serves, resolve

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")


def test_station_codes():
    assert [MADRID.code_for(o) for o in ("renfe", "ouigo", "iryo")] == ["MADRI", "MT1", "X0000"]
    assert [resolve("Valencia").code_for(o) for o in ("renfe", "ouigo", "iryo")] == ["VALEN", "7103216", "03216"]
    assert resolve("Vigo").code_for("ouigo") is None
    assert ouigo_serves(MADRID, BARCELONA) and not ouigo_serves(MADRID, resolve("Vigo"))
    with pytest.raises(UsageError, match="Quieres decir"):
        resolve("Barzelona Sants")


def test_cuenca_is_the_fast_station():
    assert resolve("Cuenca").code == "03208"
