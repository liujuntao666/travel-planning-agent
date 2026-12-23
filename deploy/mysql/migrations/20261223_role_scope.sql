-- 角色能力数据化：角色身份不再由代码里的编码判断，改由表中字段驱动
-- 适用：已部署过 01_schema.sql 的环境，重复执行前请确认列不存在
ALTER TABLE `t_role`
  ADD COLUMN `is_super` tinyint NOT NULL DEFAULT 0 COMMENT '是否超级管理员：1-直通全部权限' AFTER `status`,
  ADD COLUMN `login_scope` varchar(8) NOT NULL DEFAULT 'ANY' COMMENT '登录侧别：B-管理后台，C-C端，ANY-两端' AFTER `is_super`,
  ADD COLUMN `builtin_flag` tinyint NOT NULL DEFAULT 0 COMMENT '是否内置角色：1-禁止删除' AFTER `login_scope`;

-- 内置角色回填：ADMIN 超级管理员且仅后台，OPERATOR 仅后台，USER 仅 C 端
UPDATE `t_role` SET `is_super` = 1, `login_scope` = 'B', `builtin_flag` = 1 WHERE `role_code` = 'ADMIN';
UPDATE `t_role` SET `login_scope` = 'B', `builtin_flag` = 1 WHERE `role_code` = 'OPERATOR';
UPDATE `t_role` SET `login_scope` = 'C', `builtin_flag` = 1 WHERE `role_code` = 'USER';
-- 其余自定义角色保持 login_scope=ANY（两端均可），可在管理后台按需调整
