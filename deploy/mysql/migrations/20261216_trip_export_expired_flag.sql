-- ============================================================================
-- 增量迁移：行程导出记录补 expired_flag 字段
-- 背景：TripExport 模型已声明 expired_flag（scheduler 清理过期文件后置 1，
--       列表接口默认过滤），但 01_schema.sql 与存量库均缺该列，
--       导致 GET/POST /api/v1/trips/{id}/exports 直接 500（1054 Unknown column）。
-- 适用对象：已初始化过 deploy/mysql/init/01_schema.sql 的存量数据库
-- 执行方式：mysql -u travel -p travel_planning < 20261216_trip_export_expired_flag.sql
-- ============================================================================

SET NAMES utf8mb4;

ALTER TABLE `t_trip_export`
  ADD COLUMN `expired_flag` tinyint NULL DEFAULT 0 COMMENT '文件过期标记：1-已清理，0-有效' AFTER `fail_reason`;
