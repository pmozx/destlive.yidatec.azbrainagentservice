"""语音质检域：质检任务、结果、单通报告、步骤台账、回调台账与管理发现/复核，表前缀 ``sbp_ai_voice_``。

按 GSI v3 契约重建的 7 张表按 ADR-0012 判据分层：``qc_job`` / ``qc_result`` / ``qc_report`` /
``finding`` / ``review`` 为五层（对外资源），``qc_step`` / ``qc_callback_ledger`` 为三层
（内部支撑，只有 model + schema + crud）。导入 ``bootstrap`` 即把 7 张表注册进元数据。
"""
