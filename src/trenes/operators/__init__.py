from trenes.operators import iryo, ouigo, renfe
from trenes.operators.base import Operator

MODULES: dict[str, Operator] = {"renfe": renfe, "ouigo": ouigo, "iryo": iryo}
