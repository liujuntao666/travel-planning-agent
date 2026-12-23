-- 字典管理与操作审计：新增操作日志表、用户敏感字段密文列与新菜单权限
-- 适用：已部署过 01_schema.sql 的环境；重复执行前请确认列与表不存在

-- 1) 用户邮箱/手机号改为存密文，另加 HMAC 盲索引列用于唯一性判断与按值查询
ALTER TABLE `t_user`
  MODIFY COLUMN `email` varchar(512) NULL COMMENT '邮箱密文（AES-GCM，Base64 后存入）',
  MODIFY COLUMN `phone` varchar(255) NULL COMMENT '手机号密文（AES-GCM，Base64 后存入）',
  ADD COLUMN `email_hash` varchar(64) NULL COMMENT '邮箱 HMAC 盲索引' AFTER `email`,
  ADD COLUMN `phone_hash` varchar(64) NULL COMMENT '手机号 HMAC 盲索引' AFTER `phone`,
  ADD KEY `idx_user_email_hash` (`email_hash`),
  ADD KEY `idx_user_phone_hash` (`phone_hash`);

-- 说明：历史明文由后端启动时的一次性迁移加密并回填 *_hash，无需在 SQL 里处理

-- 2) 后台操作审计日志表
CREATE TABLE IF NOT EXISTS `t_operation_log` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `operator_id` bigint NULL COMMENT '操作人用户ID',
  `operator_name` varchar(64) NULL COMMENT '操作人账号',
  `module` varchar(32) NOT NULL COMMENT '业务模块：rbac / ops / dict / file',
  `action` varchar(32) NOT NULL COMMENT '动作：CREATE / UPDATE / DELETE / GRANT',
  `target_type` varchar(32) NULL COMMENT '对象类型',
  `target_id` varchar(64) NULL COMMENT '对象主键',
  `summary` varchar(255) NULL COMMENT '一句话描述',
  `before_json` text NULL COMMENT '变更前字段快照（JSON）',
  `after_json` text NULL COMMENT '变更后字段快照（JSON）',
  `ip` varchar(64) NULL COMMENT '来源IP',
  `trace_id` varchar(64) NULL COMMENT '请求追踪号',
  `result` varchar(16) NULL DEFAULT 'SUCCESS' COMMENT '结果：SUCCESS / FAIL',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '操作时间',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `deleted` tinyint NOT NULL DEFAULT 0 COMMENT '逻辑删除：0-未删除，1-已删除',
  PRIMARY KEY (`id`),
  KEY `idx_op_log_module_time` (`module`, `created_at`),
  KEY `idx_op_log_operator_time` (`operator_id`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='后台操作审计日志表';

-- 3) 菜单与接口权限：字典管理、操作日志
INSERT INTO `t_menu` (`id`, `menu_code`, `menu_name`, `parent_id`, `path`, `icon`, `sort_no`, `status`)
VALUES (12, 'admin_dicts', '字典管理', 4, '/admin/dicts', 'book', 8, 1),
       (13, 'admin_oplogs', '操作日志', 4, '/admin/oplogs', 'log', 9, 1)
ON DUPLICATE KEY UPDATE `menu_name` = VALUES(`menu_name`), `path` = VALUES(`path`);

INSERT INTO `t_permission` (`id`, `permission_code`, `permission_name`, `resource`, `method`, `api_path`, `status`)
VALUES (27, 'system:dict:read', '查看字典', 'system', 'GET', '/api/v1/admin/styles', 1),
       (28, 'system:dict:write', '维护字典', 'system', 'POST', '/api/v1/admin/styles', 1),
       (29, 'system:oplog:read', '查看操作日志', 'system', 'GET', '/api/v1/admin/operations', 1)
ON DUPLICATE KEY UPDATE `permission_name` = VALUES(`permission_name`);

-- 4) 授权：超级管理员全量；运营只给读权限，写按钮在前端按权限码隐藏
INSERT IGNORE INTO `t_role_menu` (`role_id`, `menu_id`)
SELECT r.id, m.id FROM `t_role` r, `t_menu` m
WHERE r.role_code IN ('ADMIN', 'OPERATOR') AND m.menu_code IN ('admin_dicts', 'admin_oplogs');

INSERT IGNORE INTO `t_role_permission` (`role_id`, `permission_id`)
SELECT r.id, p.id FROM `t_role` r, `t_permission` p
WHERE r.role_code = 'ADMIN' AND p.permission_code IN ('system:dict:read', 'system:dict:write', 'system:oplog:read');

INSERT IGNORE INTO `t_role_permission` (`role_id`, `permission_id`)
SELECT r.id, p.id FROM `t_role` r, `t_permission` p
WHERE r.role_code = 'OPERATOR' AND p.permission_code IN ('system:dict:read', 'system:oplog:read');
