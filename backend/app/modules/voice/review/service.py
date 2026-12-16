"""复核申诉服务：原值快照保留、新行记录覆写关系、决定人须与发起人分离。

两条硬口径：

1. **原始 AI 判断永不被覆盖**：创建复核时从 ``qc_result`` 快照 ``original_value``（忽略客户端传入值），
   本服务对 ``qc_result`` 只读不写；同一规则多次申诉 / 修正各建一行，原值互不覆盖；
2. **决定人与发起人分离**：``approved`` / ``rejected`` 必须给出 ``decided_by`` 且不能等于 ``reviewer_id``；
   已终态记录不可再修改，``pending`` 时不允许填写决定人 / 决定时间。
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.exceptions import CustomException
from app.core.query import PageRequest, Query
from app.modules.voice.qc_result.crud import VoiceQcResultCRUD
from app.modules.voice.qc_result.model import VoiceQcResultModel

from .crud import VoiceReviewCRUD
from .model import (
    REVIEW_STATUSES,
    REVIEW_STATUS_PENDING,
    REVIEW_TYPES,
    REVIEW_TYPE_CORRECTION,
    REVIEWER_ROLES,
)
from .schema import (
    VoiceReviewCreateSchema,
    VoiceReviewOutSchema,
    VoiceReviewQueryParam,
    VoiceReviewUpdateSchema,
)

#: 整单申诉（rule_id 为 NULL）时 original_value 快照的作用域标记
WHOLE_ORDER_SCOPE = "whole_order"


class VoiceReviewService:
    """复核申诉域服务（口径见模块 docstring）。"""

    def __init__(self, db: AsyncSession) -> None:
        """绑定会话与复核申诉 CRUD。"""
        self.db = db
        self.crud = VoiceReviewCRUD(db)

    async def page(
        self,
        page: PageRequest,
        search: VoiceReviewQueryParam | None = None,
    ) -> PageResultSchema[VoiceReviewOutSchema]:
        """分页查询复核记录，默认按创建时间倒序。

        Args:
            page: 分页与排序请求；没传排序时按创建时间、主键倒序。
            search: 任务 / 结果 / 规则 / 类型 / 发起人 / 状态筛选，可叠加。

        Returns:
            PageResultSchema[VoiceReviewOutSchema]: 分页结果。
        """
        return await self.crud.page(
            page.with_default_order([("created_time", "desc"), ("id", "desc")]),
            query=Query.of(search),
            out_schema=VoiceReviewOutSchema,
        )

    async def detail(self, review_id: str) -> VoiceReviewOutSchema:
        """查询单条复核记录。

        Args:
            review_id: 复核业务标识。

        Returns:
            VoiceReviewOutSchema: 复核详情。

        Raises:
            CustomException: 记录不存在时 404。
        """
        return await self.crud.get_or_404(
            review_id=review_id,
            msg="复核记录不存在",
            out_schema=VoiceReviewOutSchema,
        )

    async def create(self, data: VoiceReviewCreateSchema) -> VoiceReviewOutSchema:
        """发起申诉 / 修正：从 qc_result 快照 original_value，不修改原始判定。

        Args:
            data: 复核记录；review_id 唯一，result_id 必须存在且属于 job_id；
                rule_id 为空表示整单申诉，非空必须命中该结果的 rule_results。

        Returns:
            VoiceReviewOutSchema: 新建后的复核行（original_value 为服务端快照）。

        Raises:
            CustomException: 枚举非法、result 不存在或不匹配、规则判定行不存在、
                correction 缺 corrected_value、review_id 重复，400。
        """
        self._validate_enum("review_type", data.review_type, REVIEW_TYPES)
        if data.reviewer_role is not None:
            self._validate_enum("reviewer_role", data.reviewer_role, REVIEWER_ROLES)
        if data.review_type == REVIEW_TYPE_CORRECTION and data.corrected_value is None:
            raise CustomException(
                msg="修正类型必须填写 corrected_value",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        existing = await self.crud.get(review_id=data.review_id)
        if existing is not None:
            raise CustomException(
                msg=f"复核记录已存在：{data.review_id}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        result = await VoiceQcResultCRUD(self.db).get(result_id=data.result_id)
        if result is None:
            raise CustomException(
                msg=f"判定结果不存在：{data.result_id}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if result.job_id != data.job_id:
            raise CustomException(
                msg=f"判定结果 {data.result_id} 不属于任务 {data.job_id}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        # 客户端传入的 original_value 一律忽略：原值必须由服务端从 qc_result 快照
        original_value = self._snapshot_original(result, data.rule_id)
        values: dict[str, Any] = {
            "review_id": data.review_id,
            "job_id": data.job_id,
            "result_id": data.result_id,
            "rule_id": data.rule_id,
            "review_type": data.review_type,
            "reviewer_id": data.reviewer_id,
            "reviewer_role": data.reviewer_role,
            "original_value": original_value,
            "corrected_value": data.corrected_value,
            "reason": data.reason,
        }
        obj = await self.crud.create(values)
        return VoiceReviewOutSchema.model_validate(obj)

    async def update(self, review_id: str, data: VoiceReviewUpdateSchema) -> VoiceReviewOutSchema:
        """处理复核决定：仅 pending 可改；approve / reject 必须给出与发起人不同的决定人。

        Args:
            review_id: 复核业务标识。
            data: 决定态 / 修正后值 / 说明 / 决定人；pending 时不允许填写决定人 / 决定时间。

        Returns:
            VoiceReviewOutSchema: 更新后的复核行（original_value 保持不变）。

        Raises:
            CustomException: 记录不存在 404；已终态、状态枚举非法、决定人缺失或与发起人相同、
                pending 却填写决定字段，400。
        """
        current = await self.crud.get_or_404(review_id=review_id, msg="复核记录不存在")
        if current.status != REVIEW_STATUS_PENDING:
            raise CustomException(
                msg=f"复核记录已终态（{current.status}），不可修改",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        payload = data.model_dump(exclude_unset=True, exclude_none=True)
        target_status = payload.get("status", REVIEW_STATUS_PENDING)
        self._validate_enum("status", target_status, REVIEW_STATUSES)
        if target_status == REVIEW_STATUS_PENDING:
            if payload.get("decided_by") is not None or payload.get("decided_time") is not None:
                raise CustomException(
                    msg="复核尚未决定时不能填写决定人 / 决定时间",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            payload.pop("status", None)
        else:
            decided_by = payload.get("decided_by")
            if decided_by is None or not str(decided_by).strip():
                raise CustomException(
                    msg="复核决定必须填写决定人 decided_by",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if str(decided_by).strip() == str(current.reviewer_id).strip():
                raise CustomException(
                    msg="复核决定人不能与发起人相同",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if payload.get("decided_time") is None:
                payload["decided_time"] = datetime.now(UTC)

        if not payload:
            return VoiceReviewOutSchema.model_validate(current)
        obj = await self.crud.update(id=current.id, data=payload)
        return VoiceReviewOutSchema.model_validate(obj)

    @staticmethod
    def _snapshot_original(result: VoiceQcResultModel, rule_id: str | None) -> dict[str, Any]:
        """把原始判定快照成 original_value：单条规则取判定行，整单取结果摘要。

        Args:
            result: 被申诉 / 修正的判定结果行（只读）。
            rule_id: 规则 ID；None 表示整单申诉。

        Returns:
            dict[str, Any]: 原值快照，入库后只增不改。

        Raises:
            CustomException: rule_id 在该结果的 rule_results 中不存在，400。
        """
        if rule_id is None:
            return {
                "scope": WHOLE_ORDER_SCOPE,
                "result_id": result.result_id,
                "job_id": result.job_id,
                "status": result.status,
                "scoring_status": result.scoring_status,
                "total_score": float(result.total_score) if result.total_score is not None else None,
                "final_grade": result.final_grade,
                "category_results": list(result.category_results or []),
            }
        rule_id = rule_id.strip()
        for item in result.rule_results or []:
            if isinstance(item, dict) and item.get("rule_id") == rule_id:
                return dict(item)
        raise CustomException(
            msg=f"规则判定结果不存在：{rule_id}",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    @staticmethod
    def _validate_enum(name: str, value: str, allowed: tuple[str, ...]) -> None:
        """校验枚举字段落在模型常量的封闭集合内。

        Args:
            name: 字段名（用于错误文案）。
            value: 待校验值。
            allowed: 允许的取值集合。

        Raises:
            CustomException: 取值不在集合内，400。
        """
        if value not in allowed:
            raise CustomException(
                msg=f"{name} 非法：{value}；可选值：{'/'.join(allowed)}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )


__all__ = ["VoiceReviewService"]
