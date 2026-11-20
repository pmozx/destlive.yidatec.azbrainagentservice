"""GSI 业务 · ``faq/faq``。"""

from .model import SbpFaqModel
from .schema import SbpFaqOutSchema, SbpFaqQueryParam

__all__ = [
    "SbpFaqModel",
    "SbpFaqOutSchema",
    "SbpFaqQueryParam",
]
