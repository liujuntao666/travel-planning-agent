-- ============================================================================
-- 增量迁移：行程归档标记与生命周期状态解耦
-- 适用对象：已初始化过 deploy/mysql/init/01_schema.sql 的存量数据库
-- 执行方式：mysql -u travel -p travel_planning < 20261212_trip_archive_flag.sql
-- 说明：历史归档数据以 status=0 表示，迁移后转为 archived_flag=1，并把 status
--       恢复为 1（正常），避免 status=0 继续参与生命周期过滤。
-- ============================================================================

SET NAMES utf8mb4;

ALTER TABLE `t_trip`
  ADD COLUMN `archived_flag` tinyint NOT NULL DEFAULT 0 COMMENT '归档标记：1-已归档，0-正常；与 status 解耦' AFTER `degrade_flag`,
  ADD COLUMN `archived_at` datetime NULL COMMENT '归档时间' AFTER `archived_flag`;

UPDATE `t_trip`
SET `archived_flag` = 1,
    `archived_at` = COALESCE(`updated_at`, NOW()),
    `status` = 1
WHERE `status` = 0;
