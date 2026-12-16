"""管理发现服务：跨通话发现的增改查、处理状态跟踪与证据引用回查。

证据引用（``evidence``）约定可识别的键：``report_ids`` / ``job_ids`` / ``result_ids`` / ``rule_ids``
（均为字符串数组）。每个被引用的 ID 都必须回查得到真实行；``rule_ids`` 必须出现在被引用
报告 / 任务 / 结果对应的 ``qc_result.rule_results[].rule_id`` 中，不能指向不存在的规则判定行。
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.exceptions import CustomException
from app.core.query import PageRequest, Query
from app.modules.voice.qc_job.crud import VoiceQcJobCRUD
from app.modules.voice.qc_result.crud import VoiceQcResultCRUD
from app.modules.voice.qc_result.model import VoiceQcResultModel
from app.modules.voice.qc_report.crud import VoiceQcReportCRUD

from .crud import VoiceFindingCRUD
from .model import (
    FINDING_SEVERITIES,
    FINDING_SCOPES,
    FINDING_STATUSES,
    FINDING_STATUS_IN_PROGRESS,
    FINDING_STATUS_OPEN,
    FINDING_STATUS_RESOLVED,
    FINDING_STATUS_WONTFIX,
)
from .schema import (
    VoiceFindingCreateSchema,
    VoiceFindingOutSchema,
    VoiceFindingQueryParam,
    VoiceFindingUpdateSchema,
)

#: 证据引用里会做回查的 ID 数组键名
EVIDENCE_ID_KEYS: tuple[str, ...] = ("report_ids", "job_ids", "result_ids", "rule_ids")


class VoiceFindingService:
    """管理发现域服务（口径见模块 docstring）。"""

    def __init__(self, db: AsyncSession) -> None:
        """绑定会话与管理发现 CRUD。"""
        self.db = db
        self.crud = VoiceFindingCRUD(db)

    async def page(
        self,
        page: PageRequest,
        search: VoiceFindingQueryParam | None = None,
    ) -> PageResultSchema[VoiceFindingOutSchema]:
        """分页查询管理发现，默认按创建时间倒序。

        Args:
            page: 分页与排序请求；没传排序时按创建时间、主键倒序。
            search: 范围 / 类型 / 严重度 / 状态 / 标题 / 责任人筛选，可叠加。

        Returns:
            PageResultSchema[VoiceFindingOutSchema]: 分页结果。
        """
        return await self.crud.page(
            page.with_default_order([("created_time", "desc"), ("id", "desc")]),
            query=Query.of(search),
            out_schema=VoiceFindingOutSchema,
        )

    async def detail(self, finding_id: str) -> VoiceFindingOutSchema:
        """查询单条管理发现。

        Args:
            finding_id: 发现业务标识。

        Returns:
            VoiceFindingOutSchema: 发现详情。

        Raises:
            CustomException: 记录不存在时 404。
        """
        return await self.crud.get_or_404(
            finding_id=finding_id,
            msg="管理发现不存在",
            out_schema=VoiceFindingOutSchema,
        )

    async def create(self, data: VoiceFindingCreateSchema) -> VoiceFindingOutSchema:
        """登记一条跨通话管理发现。

        Args:
            data: 发现内容与证据引用；finding_id 唯一，scope / severity 落在模型枚举内。

        Returns:
            VoiceFindingOutSchema: 新建后的发现行。

        Raises:
            CustomException: 枚举非法、finding_id 重复、证据引用失效，400。
        """
        self._validate_enum("scope", data.scope, FINDING_SCOPES)
        self._validate_enum("severity", data.severity, FINDING_SEVERITIES)
        existing = await self.crud.get(finding_id=data.finding_id)
        if existing is not None:
            raise CustomException(
                msg=f"管理发现已存在：{data.finding_id}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if data.evidence:
            await self._validate_evidence(data.evidence)
        obj = await self.crud.create(data)
        return VoiceFindingOutSchema.model_validate(obj)

    async def update(self, finding_id: str, data: VoiceFindingUpdateSchema) -> VoiceFindingOutSchema:
        """更新管理发现与处理状态（resolved / wontfix 记录完成时间，重新打开清空）。

        Args:
            finding_id: 发现业务标识。
            data: 只传要改的字段；severity / status 枚举当场校验，evidence 重新回查。

        Returns:
            VoiceFindingOutSchema: 更新后的发现行。

        Raises:
            CustomException: 记录不存在 404；枚举非法、证据引用失效 400。
        """
        current = await self.crud.get_or_404(finding_id=finding_id, msg="管理发现不存在")
        payload = data.model_dump(exclude_unset=True, exclude_none=True)
        if "severity" in payload:
            self._validate_enum("severity", payload["severity"], FINDING_SEVERITIES)
        target_status = payload.get("status")
        if target_status is not None:
            self._validate_enum("status", target_status, FINDING_STATUSES)
        if payload.get("evidence"):
            await self._validate_evidence(payload["evidence"])

        if target_status in (FINDING_STATUS_RESOLVED, FINDING_STATUS_WONTFIX):
            if payload.get("resolved_time") is None and not (
                current.resolved_time is not None and current.status == target_status
            ):
                payload["resolved_time"] = datetime.now(UTC)
        elif target_status in (FINDING_STATUS_OPEN, FINDING_STATUS_IN_PROGRESS):
            payload["resolved_time"] = None

        if not payload:
            return VoiceFindingOutSchema.model_validate(current)
        obj = await self.crud.update(id=current.id, data=payload)
        return VoiceFindingOutSchema.model_validate(obj)

    async def _validate_evidence(self, evidence: dict[str, Any]) -> None:
        """回查证据引用的报告 / 任务 / 结果 / 规则判定行，确保每个引用都指得回真实行。

        Args:
            evidence: 证据引用字典，可含 report_ids / job_ids / result_ids / rule_ids 数组。

        Raises:
            CustomException: 引用形状非法、缺少可校验目标或引用了不存在的行，400。
        """
        id_lists: dict[str, list[str]] = {}
        for key in EVIDENCE_ID_KEYS:
            value = evidence.get(key)
            if value is None:
                continue
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise CustomException(
                    msg=f"证据引用 {key} 必须是字符串数组",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if value:
                id_lists[key] = [item.strip() for item in value]
        if not id_lists:
            raise CustomException(
                msg="证据引用缺少可校验的目标：report_ids / job_ids / result_ids / rule_ids",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        results: dict[str, VoiceQcResultModel] = {}
        for report_id in id_lists.get("report_ids", []):
            report = await VoiceQcReportCRUD(self.db).get(report_id=report_id)
            if report is None:
                raise CustomException(
                    msg=f"证据引用指向不存在的单通报告：{report_id}",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            result = await VoiceQcResultCRUD(self.db).get(result_id=report.result_id)
            if result is not None:
                results[result.result_id] = result
        for job_id in id_lists.get("job_ids", []):
            job = await VoiceQcJobCRUD(self.db).get(job_id=job_id)
            if job is None:
                raise CustomException(
                    msg=f"证据引用指向不存在的质检任务：{job_id}",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            result = await VoiceQcResultCRUD(self.db).get(job_id=job_id)
            if result is not None:
                results[result.result_id] = result
        for result_id in id_lists.get("result_ids", []):
            result = await VoiceQcResultCRUD(self.db).get(result_id=result_id)
            if result is None:
                raise CustomException(
                    msg=f"证据引用指向不存在的判定结果：{result_id}",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            results[result.result_id] = result

        rule_ids = id_lists.get("rule_ids", [])
        if rule_ids:
            if not results:
                raise CustomException(
                    msg="证据引用 rule_ids 需配合 report_ids / job_ids / result_ids 指明所属判定结果",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            known_rule_ids = {
                item.get("rule_id")
                for result in results.values()
                for item in (result.rule_results or [])
                if isinstance(item, dict)
            }
            for rule_id in rule_ids:
                if rule_id not in known_rule_ids:
                    raise CustomException(
                        msg=f"证据引用的规则判定行不存在：{rule_id}",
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


__all__ = ["VoiceFindingService"]
