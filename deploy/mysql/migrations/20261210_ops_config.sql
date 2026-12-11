-- ============================================================================
-- 增量迁移：线路库与智能体话术风格（B 端运营配置）
-- 适用对象：已初始化过 deploy/mysql/init/01_schema.sql 的存量数据库
-- 执行方式：mysql -u travel -p travel_planning < 20261210_ops_config.sql
-- 说明：菜单与权限由后端启动时的 seed_rbac 幂等补齐，本脚本只建表。
-- ============================================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `t_route_template` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `route_code` varchar(64) NOT NULL COMMENT '线路编码，业务唯一',
  `title` varchar(128) NOT NULL COMMENT '线路标题',
  `city` varchar(64) NULL COMMENT '主要目的地城市',
  `day_count` int NULL DEFAULT 3 COMMENT '行程天数',
  `tags` varchar(255) NULL COMMENT '标签，逗号分隔',
  `summary` varchar(512) NULL COMMENT '线路摘要',
  `content` text NULL COMMENT '行程要点文本',
  `status` tinyint NULL DEFAULT 1 COMMENT '状态：1-启用，0-停用',
  `sort_no` int NULL DEFAULT 0 COMMENT '排序号',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `deleted` tinyint NOT NULL DEFAULT 0 COMMENT '逻辑删除：0-未删除，1-已删除',
  PRIMARY KEY (`id`),
  UNIQUE KEY `AK_t_route_template_code` (`route_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='线路库模板表：运营沉淀的可复用线路（B 端运营配置）';

CREATE TABLE IF NOT EXISTS `t_agent_persona` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `persona_code` varchar(32) NOT NULL COMMENT '风格编码，业务唯一',
  `persona_name` varchar(64) NOT NULL COMMENT '风格名称',
  `tone` varchar(32) NULL COMMENT '语气：专业 / 亲切 / 幽默',
  `greeting` varchar(255) NULL COMMENT '开场白',
  `system_prompt` text NULL COMMENT '系统提示词',
  `status` tinyint NULL DEFAULT 1 COMMENT '状态：1-启用，0-停用',
  `sort_no` int NULL DEFAULT 0 COMMENT '排序号',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `deleted` tinyint NOT NULL DEFAULT 0 COMMENT '逻辑删除：0-未删除，1-已删除',
  PRIMARY KEY (`id`),
  UNIQUE KEY `AK_t_agent_persona_code` (`persona_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='智能体话术风格表：运营配置的语气与提示词（B 端运营配置）';
