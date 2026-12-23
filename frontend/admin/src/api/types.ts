export interface PageResult<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface UserInfo {
  id: number
  username: string | null
  open_id: string
  nickname: string | null
  email: string | null
  phone: string | null
  avatar_url: string | null
  role: string
  status: number
  last_login_at: string | null
}

export interface MenuNode {
  id: number
  menu_code: string
  menu_name: string
  path: string | null
  icon: string | null
  children: MenuNode[]
}

export interface MePayload {
  user: UserInfo
  roles: string[]
  permissions: string[]
  menus: MenuNode[]
  is_admin: boolean
  session: { count: number; backend: string }
}

export interface LoginResult extends MePayload {
  access_token: string
  token_type: string
  expires_in: number
}

export interface Captcha {
  captcha_id: string
  image: string
  expires_in: number
  debug_code?: string
}

export interface Role {
  id: number
  role_code: string
  role_name: string
  description: string | null
  status: number
  is_super?: number
  login_scope?: string
  builtin_flag?: number
  created_at: string | null
}

export interface MenuItem {
  id: number
  menu_code: string
  menu_name: string
  parent_id: number | null
  path: string | null
  icon: string | null
  sort_no: number
  status: number
}

export interface PermissionItem {
  id: number
  perm_code: string
  perm_name: string
  resource: string | null
  method: string | null
  api_path: string | null
  description: string | null
  status: number
}

export interface AdminUser {
  id: number
  username: string | null
  open_id: string
  nickname: string | null
  email: string | null
  phone: string | null
  role: string
  status: number
  last_login_at: string | null
  roles: { id: number; role_code: string; role_name: string }[]
}

export interface RoleGrants {
  role_id: number
  menu_ids: number[]
  permission_ids: number[]
}

export interface UserAuthz {
  user_id: number
  username: string | null
  roles: string[]
  permissions: string[]
  menus: MenuNode[]
  is_admin: boolean
}

export interface Overview {
  roles: number
  menus: number
  permissions: number
  users: number
  trips: number
  archived_trips: number
  conversations: number
  exports: number
  tool_calls: number
  tool_degraded: number
  tool_degrade_rate: number
  active_users_30d: number
  redis_backend: string
}

export interface TrendPoint {
  date: string
  trips: number
  conversations: number
  exports: number
  tool_calls: number
}

export interface TrendResponse {
  days: number
  items: TrendPoint[]
}

export interface EventTypeCount {
  event_type: string
  count: number
}

export interface EventStatsPoint {
  date: string
  total: number
  counts: Record<string, number>
}

export interface EventStats {
  days: number
  total: number
  types: EventTypeCount[]
  items: EventStatsPoint[]
}

export interface TagHit {
  tag_code: string
  tag_name: string
  users: number
  ratio: number
}

export interface TagDimension {
  dimension: string
  users: number
  ratio: number
  tags: TagHit[]
}

export interface TagDistribution {
  total_users: number
  tagged_users: number
  tagged_ratio: number
  dimensions: TagDimension[]
}

export interface ToolCallLog {
  id: number
  call_id: string | null
  trace_id: string | null
  tool_type: string
  status: string
  degrade_flag: number | null
  cost_ms: number | null
  result_count: number | null
  response_summary: string | null
  error_code: string | null
  error_msg: string | null
  called_at: string | null
}

export interface RouteTemplate {
  id: number
  route_code: string
  title: string
  city: string | null
  day_count: number | null
  tags: string | null
  summary: string | null
  content: string | null
  status: number
  sort_no: number
  created_at: string | null
}

export interface TravelStyle {
  id: number
  style_code: string
  style_name: string
  min_poi_per_day: number | null
  max_poi_per_day: number | null
  pace: string | null
  poi_weight: number | null
  drive_limit_km: number | null
  // 1 强制午休，0 不强制
  nap_required: number
  description: string | null
  status: number
  created_at: string | null
}

export interface DictTag {
  id: number
  tag_code: string
  tag_name: string
  category: string | null
  description: string | null
  status: number
  sort_no: number
  created_at: string | null
}

export interface OperationLog {
  id: number
  operator_id: number | null
  operator_name: string | null
  module: string
  action: string
  target_type: string | null
  target_id: string | number | null
  summary: string | null
  before_json: string | null
  after_json: string | null
  ip: string | null
  trace_id: string | null
  result: string | null
  created_at: string | null
}

export interface AgentPersona {
  id: number
  persona_code: string
  persona_name: string
  tone: string | null
  greeting: string | null
  system_prompt: string | null
  status: number
  sort_no: number
  created_at: string | null
}
