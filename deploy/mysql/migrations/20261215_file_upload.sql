-- ============================================================================
-- 增量迁移：用户文件分片上传与断点续传
-- 适用对象：已初始化过 deploy/mysql/init/01_schema.sql 的存量数据库
-- 执行方式：mysql -u travel -p travel_planning < 20261215_file_upload.sql
-- ============================================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `t_stored_file` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `file_id` varchar(36) NOT NULL COMMENT '对外文件标识',
  `user_id` bigint NOT NULL COMMENT '上传用户ID',
  `filename` varchar(255) NOT NULL COMMENT '原始文件名',
  `content_type` varchar(128) NULL COMMENT 'MIME 类型',
  `total_size` int NOT NULL COMMENT '文件总字节数',
  `chunk_size` int NOT NULL COMMENT '分片大小（字节）',
  `total_chunks` int NOT NULL COMMENT '分片总数',
  `uploaded_chunks` text NOT NULL COMMENT '已上传分片下标 JSON 数组',
  `status` tinyint NOT NULL DEFAULT 1 COMMENT '状态：1-上传中，2-已完成',
  `sha256` varchar(64) NULL COMMENT '文件 sha256，用于秒传与完整性校验',
  `storage_path` varchar(512) NULL COMMENT '服务端存储路径',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `deleted` tinyint NOT NULL DEFAULT 0 COMMENT '逻辑删除：0-未删除，1-已删除',
  PRIMARY KEY (`id`),
  UNIQUE KEY `AK_t_stored_file_id` (`file_id`),
  KEY `idx_stored_file_user` (`user_id`),
  KEY `idx_stored_file_sha` (`user_id`, `sha256`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='用户文件表：分片上传、断点续传与秒传元数据';
