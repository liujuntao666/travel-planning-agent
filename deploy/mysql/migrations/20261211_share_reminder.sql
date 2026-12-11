-- ============================================================================
-- 增量迁移：公开分享令牌与出行提醒标记
-- 适用对象：已初始化过 deploy/mysql/init/01_schema.sql 的存量数据库
-- 执行方式：mysql -u travel -p travel_planning < 20261211_share_reminder.sql
-- 说明：本脚本只执行一次；重复执行会因列已存在而报错，属预期保护。
-- ============================================================================

SET NAMES utf8mb4;

ALTER TABLE `t_trip`
  ADD COLUMN `share_token` varchar(32) NULL COMMENT '公开分享令牌，为空表示未分享' AFTER `degrade_flag`,
  ADD COLUMN `reminder_sent_at` datetime NULL COMMENT '出发提醒邮件发送时间，用于幂等' AFTER `share_token`,
  ADD UNIQUE KEY `AK_t_trip_share_token` (`share_token`);
