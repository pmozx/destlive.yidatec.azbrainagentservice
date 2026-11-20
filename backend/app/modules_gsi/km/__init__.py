"""GSI 业务模块 ``km``：知识文档、按团队生效关系、生效快照。

``doc`` 与 ``doc_record`` 是原表直出资源，CRUD 与服务由
``app/modules_gsi/resources.py`` 的声明表生成，这里只导出模型与 schema。
"""

from .doc import SbpKmDocModel, SbpKmDocOutSchema, SbpKmDocQueryParam
from .doc_publication import (
    SbpKmDocPublicationCRUD,
    SbpKmDocPublicationModel,
    SbpKmDocPublicationOutSchema,
    SbpKmDocPublicationQueryParam,
    SbpKmDocPublicationService,
)
from .doc_record import (
    SbpKmDocRecordDetailOutSchema,
    SbpKmDocRecordModel,
    SbpKmDocRecordOutSchema,
    SbpKmDocRecordQueryParam,
)

__all__ = [
    "SbpKmDocModel",
    "SbpKmDocOutSchema",
    "SbpKmDocPublicationCRUD",
    "SbpKmDocPublicationModel",
    "SbpKmDocPublicationOutSchema",
    "SbpKmDocPublicationQueryParam",
    "SbpKmDocPublicationService",
    "SbpKmDocQueryParam",
    "SbpKmDocRecordDetailOutSchema",
    "SbpKmDocRecordModel",
    "SbpKmDocRecordOutSchema",
    "SbpKmDocRecordQueryParam",
]
