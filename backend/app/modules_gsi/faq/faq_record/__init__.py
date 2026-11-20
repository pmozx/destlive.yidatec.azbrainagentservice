"""GSI 业务 · ``faq/faq_record``。"""

from .model import SbpFaqRecordModel
from .schema import (
    SbpFaqRecordDetailOutSchema,
    SbpFaqRecordOutSchema,
    SbpFaqRecordQueryParam,
)

__all__ = [
    "SbpFaqRecordDetailOutSchema",
    "SbpFaqRecordModel",
    "SbpFaqRecordOutSchema",
    "SbpFaqRecordQueryParam",
]
