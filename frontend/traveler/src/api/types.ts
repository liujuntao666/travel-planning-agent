export interface User {
  id: number
  open_id: string
  username?: string | null
  nickname: string | null
  email?: string | null
  phone?: string | null
  avatar_url?: string | null
  source?: string
  role?: string
  status?: number
  last_login_at?: string | null
}

export interface ConversationSummary {
  id: number
  title: string | null
  last_intent: string | null
  current_trip_id: number | null
  message_count: number | null
  last_message_at: string | null
}

export interface Message {
  id: number
  seq: number
  role: 'USER' | 'ASSISTANT' | string
  content: string
  content_type: string
  intent: string | null
  stream_flag: number
  created_at: string | null
}

export interface SlotInfo {
  value: string | null
  label: string
  required: boolean
  filled: boolean
  confidence: number | null
  ask_count: number
}

export interface ConversationDetail {
  id: number
  user_id: number
  title: string | null
  last_intent: string | null
  status: number
  current_trip_id: number | null
  message_count: number
  messages: Message[]
  slots: Record<string, SlotInfo>
  missing_slots: string[]
  trip: Trip | null
}

export type ItemType = 'POI' | 'RESTAURANT' | 'TRANSPORT' | 'FREE'
export type Period = 'MORNING' | 'AFTERNOON' | 'EVENING' | 'MEAL'

export interface TripItem {
  id?: number
  trip_day_id?: number
  seq: number
  period: Period | string
  item_type: ItemType | string
  ref_id?: number | null
  ref_name: string
  start_time?: string | null
  end_time?: string | null
  duration_min?: number | null
  distance_km?: number | null
  travel_min?: number | null
  ticket_price?: number | null
  booking_required?: number | null
  booking_advance_days?: number | null
  degrade_flag?: number | null
  note?: string | null
}

export interface Lodging {
  id?: number
  hotel_id?: number | null
  hotel_name?: string | null
  room_type?: string | null
  check_in?: string | null
  check_out?: string | null
  nights?: number | null
  price_per_night?: number | null
  total_price?: number | null
  rooms?: number | null
  distance_to_scenic?: number | null
  score?: number | null
  data_source?: string | null
  degrade_flag?: number | null
}

export interface WeatherDay {
  date?: string
  condition?: string
  high?: number | null
  low?: number | null
  wind?: string | null
  data_source?: string | null
  degrade_flag?: number | null
}

export interface TripDay {
  id?: number
  day_index: number
  day_date: string
  city: string
  theme: string
  pace?: string | null
  remark?: string | null
  weather?: WeatherDay | null
  items: TripItem[]
  lodging?: Lodging | null
}

export interface TransportLeg {
  id?: number
  leg_index: number
  transport_type: string
  carrier?: string | null
  trip_no?: string | null
  from_city?: string | null
  to_city?: string | null
  dep_station?: string | null
  arr_station?: string | null
  dep_time?: string | null
  arr_time?: string | null
  duration_min?: number | null
  price?: number | null
  // 航班票价是按航程估算的区间，price 为区间中值，前端优先展示区间
  price_min?: number | null
  price_max?: number | null
  transfer_desc?: string | null
  degrade_flag?: number | null
}

export interface Budget {
  total: number
  per_person: number
  transport: number
  lodging: number
  tickets: number
  meals: number
  budget_total?: number | null
  over_budget?: boolean
  over_amount?: number
  status?: string
  suggestions?: string[]
  // 为把总费用压回预算所做的调整；fit_hint 表示压到底仍超支时的缺口说明
  fit_notes?: string[]
  fit_hint?: string
}

export interface Issue {
  level: 'ERROR' | 'WARN' | string
  day_index?: number | null
  type: string
  message: string
}

export interface VersionInfo {
  id: number
  version_no: number
  change_type: string
  change_summary: string
  total_cost: number | null
  current_flag: number
  valid_flag: number
  created_at: string | null
  base_version_id?: number | null
}

export interface TripOverview {
  title: string
  origin_city: string
  dest_cities: string
  day_count: number
  night_count: number
  people_count: number
  budget_total?: number | null
  budget_level?: string | null
  style_code: string
  style_name: string
  transport_mode?: string | null
  taboos?: string | null
  start_date: string
}

export interface Trip {
  id: number
  trip_no: string
  status?: number
  archived_flag?: number
  archived_at?: string | null
  conversation_id?: number | null
  trip: TripOverview
  days: TripDay[]
  transports: TransportLeg[]
  budget: Budget
  issues: Issue[]
  valid_flag: boolean
  degrade_notes?: string[]
  version: VersionInfo
}

export interface TripSummary {
  id: number
  trip_no: string
  title: string | null
  origin_city: string | null
  dest_cities: string | null
  day_count: number
  night_count: number | null
  people_count: number | null
  budget_total: number | null
  budget_level: string | null
  style_code: string
  status: number | null
  archived_flag: number | null
  archived_at: string | null
  degrade_flag: number | null
  conversation_id: number | null
  version_no: number | null
  start_date: string | null
  updated_at: string | null
}

export interface VersionCompare {
  base: { id: number; version_no: number; total_cost: number }
  target: { id: number; version_no: number; total_cost: number }
  added: string[]
  removed: string[]
  cost_delta: number
  summary: string
}

export interface ToolCallInfo {
  call_id: string
  tool_type: string
  status: string
  degrade: boolean
  result_count: number
  cost_ms: number
  data_source?: string | null
  error_msg?: string | null
}

export interface ChatResult {
  conversation_id: number
  intent: string
  reply: string
  slots: Record<string, string>
  missing_slots: string[]
  trip: Trip | null
  tool_calls: ToolCallInfo[]
  degraded: string[]
  trace_id: string | null
  latency_ms: number
  user_message_id: number | null
  assistant_message_id: number | null
}

export interface ExportRecord {
  id: number
  export_no: string
  format: string
  format_label?: string
  file_url: string | null
  // 带签名的短时下载地址；为空表示文件已清理或导出失败
  download_url?: string | null
  file_size?: number | null
  page_count?: number | null
  degrade_notice_count?: number | null
  status: number
  fail_reason?: string | null
  created_at?: string | null
}

export interface StyleOption {
  style_code: string
  style_name: string
  min_poi_per_day?: number
  max_poi_per_day?: number
  pace?: string
  description?: string | null
}

export interface PoiOption {
  id: number
  name: string
  city: string
  category?: string | null
  ticket_price?: number
  suggest_duration_min?: number | null
}

export interface TipsItem {
  id: number
  tips_code: string
  title: string
  city: string | null
  category: string | null
  content: string | null
  tags: string | null
  source: string | null
}

export interface Dictionaries {
  cities: string[]
  styles: StyleOption[]
  tips: Array<Pick<TipsItem, 'id' | 'tips_code' | 'title' | 'city' | 'category' | 'tags'>>
  tips_categories: string[]
}

export interface PoiItem {
  id: number
  name: string
  city: string
  address: string | null
  category: string | null
  ticket_price: number
  open_time_desc: string | null
  booking_required: number | null
  booking_advance_days: number | null
  suggest_duration_min: number | null
  rating: number | null
  degrade_flag: number | null
}

export interface HotelItem {
  id: number
  name: string
  city: string
  address: string | null
  hotel_type: string | null
  star: number | null
  score: number | null
  price_min: number
  price_max: number
  room_type: string | null
  available_rooms: number | null
}

export interface UploadMeta {
  file_id: string
  filename: string
  content_type: string | null
  total_size: number
  chunk_size: number
  total_chunks: number
  uploaded_chunks: number[]
  missing_chunks: number[]
  status: number
  sha256: string | null
  download_path: string | null
  completed?: boolean
  instant?: boolean
}

export interface SearchItem {
  type: 'poi' | 'hotel' | 'restaurant' | 'tips'
  type_label: string
  id: number
  code?: string | null
  name: string
  city?: string | null
  category?: string | null
  summary?: string | null
  price?: number | null
  rating?: number | null
  score?: number | null
}

export interface SearchResult {
  items: SearchItem[]
  total: number
  backend: 'es' | 'db' | string
  degraded: boolean
  took_ms: number
  page: number
  page_size: number
}

export interface SearchStatus {
  backend: 'es' | 'db' | string
  available: boolean
  index: string
  docs: number
  enabled: boolean
  error?: string
}

export type StreamHandler = (event: string, data: Record<string, unknown>) => void
