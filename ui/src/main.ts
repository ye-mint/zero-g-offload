import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import { LOCALES, normalizeLanguage, t, tDynamic, type LanguageCode } from './i18n';
import { version } from '../package.json';

interface UsageBucket {
  calls: number;
  ok_calls: number;
  error_calls: number;
  steps: number;
  duration_sec?: number;
  cache_hit_rate_pct?: number;
  success_rate_pct?: number;
  avg_duration_sec?: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  effective_tokens?: number;
  total_tokens: number;
  estimated_saved_main_output_tokens: number;
  cost_cny: number;
  cost_usd: number;
  label?: string;
  date?: string;
  week?: string;
  month?: string;
  start_date?: string;
  end_date?: string;
  future?: boolean;
}

interface ConversationRow extends UsageBucket {
  conversation_id: string;
  conversation_label: string;
  avg_cost_cny: number;
  avg_cost_usd: number;
}

interface ProviderUsageRow extends UsageBucket {
  provider_id: string;
  model: string;
}

interface RecentCall {
  timestamp: string;
  conversation_label: string;
  task_name: string;
  provider_id: string;
  model: string;
  status: string;
  error_code?: string;
  failover_from?: string;
  duration_sec: number;
  log_file?: string;
  log_uri?: string;
  usage: { total_tokens: number };
  cost: { total_cost_cny: number; total_cost_usd: number };
}

interface PolicyData {
  enabled: boolean;
  delegation_mode?: 'auto' | 'threshold';
  allow_auto_delegate: boolean;
  intensity: string;
  daily_limit_mode: 'tokens' | 'cost';
  context_load_threshold_pct: number;
  min_lines_threshold: number;
  min_files_threshold: number;
  min_steps_threshold: number;
  max_turns_per_task: number;
  daily_token_limit: number;
  daily_call_limit: number;
  daily_cost_limit_cny: number;
  max_call_duration_sec: number;
  idle_timeout_sec: number;
  permission_mode?: 'follow-primary' | 'read-only' | 'workspace-write' | 'danger-full-access';
  allowed_modes: string[];
}

interface UISettings {
  language: LanguageCode;
  display_currency: 'CNY' | 'USD';
  auto_refresh_enabled: boolean;
  refresh_interval_sec: number;
  show_call_details: boolean;
  debug_mode: boolean;
}

interface ProviderItem {
  id: string;
  active: boolean;
  label: string;
  adapter: string;
  model: string;
  api_key_env: string;
  base_url: string;
  command: string;
  args_template: string[];
  source?: 'preset' | 'custom';
  vendor?: string;
  api_key_configured?: boolean;
  health?: {
    ready?: boolean;
    error?: string;
    binary?: string | null;
    base_url?: string;
  };
}

interface VendorPreset {
  vendor: string;
  label: string;
  adapter: string;
  default_model: string;
  api_key_env: string;
  base_url: string;
  command: string;
}

interface PricingModelEntry {
  input_per_1m: number;
  cache_read_per_1m?: number;
  cache_write_per_1m?: number;
  output_per_1m: number;
  currency: string;
}

interface PricingData {
  display_currency: string;
  usd_to_cny: number;
  rate_source?: string;
  models?: Record<string, PricingModelEntry>;
}

interface DashboardState {
  debug_enabled?: boolean;
  settings: { ui: UISettings };
  settings_file: string;
  settings_uri: string;
  debug_log_file?: string;
  debug_log_uri?: string;
  policy: PolicyData;
  presets: Record<string, { label: string; description: string }>;
  roles?: Record<string, { description?: string; mode?: string }>;
  active_provider: string;
  fallback_provider?: string;
  role_providers?: Record<string, string>;
  providers: ProviderItem[];
  vendor_presets: VendorPreset[];
  pricing: PricingData;
  adapters: Array<{ type: string; display_name: string }>;
  mcp_exports: {
    hosts: Record<string, { title: string; note: string; config?: unknown; toml?: string; cli_example?: string }>;
  };
  usage: {
    today: UsageBucket;
    this_week: UsageBucket;
    this_month: UsageBucket;
    all_time: UsageBucket;
    by_conversation: ConversationRow[];
    by_day: UsageBucket[];
    by_week: UsageBucket[];
    by_month: UsageBucket[];
    by_provider?: ProviderUsageRow[];
    recent: RecentCall[];
  };
  doctor: {
    ready: boolean;
    active_provider: string;
    active_model: string;
    next_step?: string;
  };
}

const app = new App({ name: 'Zero-G Offload', version }, {});

let currentState: DashboardState | null = null;
let currentLang: LanguageCode = 'zh-CN';
let busy = false;
let receivedInitialResult = false;
let activePeriod: 'day' | 'week' | 'month' = 'day';
let activeMetric: 'cost' | 'tokens' = 'cost';
let selectedKeys: Record<'day' | 'week' | 'month', string | null> = {
  day: null,
  week: null,
  month: null,
};
let pollTimerId: number | null = null;

let apiModalOpen = false;
let helpModalOpen = false;
let settingsModalOpen = false;
let policyModalOpen = false;
let modalEditId: string | null = null;
let modalMode: 'preset' | 'custom' = 'preset';
let priceInputsDirty = false;
let modalPriceCurrency: 'USD' | 'CNY' = 'USD';
let quotaMode: 'tokens' | 'cost' = 'cost';
let draftDelegationMode: 'auto' | 'threshold' = 'auto';
let draftDailyTokenLimit = 0;
let draftDailyCostLimit = 0;

function el<T extends HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`Missing element #${id}`);
  return node as T;
}

// Unified yy/mm/dd date formatting across all UI surfaces
function fmtDateYYMMDD(isoDate: string): string {
  const m = (isoDate || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m) return `${m[1].slice(2)}/${m[2]}/${m[3]}`;
  const ym = (isoDate || '').match(/^(\d{4})-(\d{2})$/);
  if (ym) return `${ym[1].slice(2)}/${ym[2]}`;
  return isoDate || '-';
}

function fmtDateTimeYYMMDD(isoTs: string): string {
  const m = (isoTs || '').match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})/);
  if (m) return `${m[1].slice(2)}/${m[2]}/${m[3]} ${m[4]}`;
  return fmtDateYYMMDD(isoTs);
}

function fmtShortMMDD(isoDate: string): string {
  const m = (isoDate || '').match(/^\d{4}-(\d{2})-(\d{2})/);
  if (m) return `${m[1]}/${m[2]}`;
  return isoDate || '-';
}

function fmtWeekRange(bucket: UsageBucket, fullYear = false): string {
  if (bucket.start_date && bucket.end_date) {
    return fullYear
      ? `${fmtDateYYMMDD(bucket.start_date)}-${fmtDateYYMMDD(bucket.end_date)}`
      : `${fmtShortMMDD(bucket.start_date)}-${fmtShortMMDD(bucket.end_date)}`;
  }
  return bucket.label || bucket.week || '';
}

function fmtCompact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n || 0);
}

function fmtMoney(cny: number, usd: number, currency: string): string {
  if (currency === 'USD') return `$${Number(usd || 0).toFixed(2)}`;
  return `¥${Number(cny || 0).toFixed(2)}`;
}

function fmtSelectedMetric(bucket: UsageBucket, currency: string): string {
  return activeMetric === 'tokens'
    ? `${fmtCompact(bucket.total_tokens)} tokens`
    : fmtMoney(bucket.cost_cny, bucket.cost_usd, currency);
}

function metricNumeric(bucket: UsageBucket, currency: string): number {
  return activeMetric === 'tokens'
    ? bucket.total_tokens
    : (currency === 'USD' ? bucket.cost_usd : bucket.cost_cny);
}

function heatLevel(val: number, maxVal: number): number {
  if (val <= 0 || maxVal <= 0) return 0;
  const ratio = val / maxVal;
  if (ratio >= 0.75) return 4;
  if (ratio >= 0.5) return 3;
  if (ratio >= 0.25) return 2;
  return 1;
}

const localizedToastRenderers = new Map<string, () => void>();

function setToast(id: string, msg: string, kind: 'ok' | 'err' | '' = ''): void {
  localizedToastRenderers.delete(id);
  const node = el<HTMLSpanElement>(id);
  node.textContent = msg;
  node.className = kind ? `toast ${kind}` : 'toast';
}

function setLocalizedToast(
  id: string,
  renderMsg: (lang: LanguageCode) => string,
  kind: 'ok' | 'err' | '' = '',
): void {
  const render = (): void => {
    const node = el<HTMLSpanElement>(id);
    node.textContent = renderMsg(currentLang);
    node.className = kind ? `toast ${kind}` : 'toast';
  };
  localizedToastRenderers.set(id, render);
  render();
}

function populateApiModalSelects(lang: LanguageCode): void {
  if (!currentState) return;
  const vendorSel = el<HTMLSelectElement>('presetVendorSelect');
  const prevVendor = vendorSel.value;
  vendorSel.innerHTML = '';
  for (const v of currentState.vendor_presets) {
    const opt = document.createElement('option');
    opt.value = v.vendor;
    opt.textContent = tDynamic(lang, `vendor_${v.vendor}`, v.label);
    vendorSel.appendChild(opt);
  }
  if (prevVendor && currentState.vendor_presets.some((v) => v.vendor === prevVendor)) {
    vendorSel.value = prevVendor;
  }

  const adapterSel = el<HTMLSelectElement>('customAdapterSelect');
  const prevAdapter = adapterSel.value;
  adapterSel.innerHTML = '';
  for (const ad of currentState.adapters) {
    const opt = document.createElement('option');
    opt.value = ad.type;
    opt.textContent = tDynamic(lang, `adapter_${ad.type}`, ad.display_name);
    adapterSel.appendChild(opt);
  }
  if (prevAdapter && currentState.adapters.some((ad) => ad.type === prevAdapter)) {
    adapterSel.value = prevAdapter;
  }
}

function applyStaticTranslations(lang: LanguageCode): void {
  document.documentElement.lang = lang;
  el<HTMLHeadingElement>('appTitle').textContent = t(lang, 'appTitle');
  el<HTMLButtonElement>('refreshBtn').title = t(lang, 'refreshTitle');
  el<HTMLButtonElement>('settingsBtn').title = t(lang, 'settingsTitle');
  el<HTMLButtonElement>('helpBtn').title = t(lang, 'helpTitle');

  el<HTMLButtonElement>('currencyToggleBtn').title = t(lang, 'currencySwitchTitle');
  el<HTMLSpanElement>('statusCardLabel').textContent = t(lang, 'cardStatusTitle');
  el<HTMLSpanElement>('quotaCardLabel').textContent = t(lang, 'cardQuotaTitle');
  el<HTMLSpanElement>('totalTokCardLabel').textContent = t(lang, 'cardTotalTokensTitle');

  el<HTMLSpanElement>('activityTitle').textContent = t(lang, 'activityTitle');
  el<HTMLButtonElement>('periodDayBtn').textContent = t(lang, 'periodDay');
  el<HTMLButtonElement>('periodWeekBtn').textContent = t(lang, 'periodWeek');
  el<HTMLButtonElement>('periodMonthBtn').textContent = t(lang, 'periodMonth');
  el<HTMLButtonElement>('metricCostBtn').textContent = t(lang, 'metricCost');
  el<HTMLButtonElement>('metricTokensBtn').textContent = t(lang, 'metricTokens');
  el<HTMLSpanElement>('legendLess').textContent = t(lang, 'legendLess');
  el<HTMLSpanElement>('legendMore').textContent = t(lang, 'legendMore');

  const weekdaysBox = el<HTMLDivElement>('calWeekdays');
  weekdaysBox.innerHTML = '';
  for (const w of LOCALES[lang].weekdays) {
    const sp = document.createElement('span');
    sp.textContent = w;
    weekdaysBox.appendChild(sp);
  }

  el<HTMLSpanElement>('convTitle').textContent = t(lang, 'convTitle');
  el<HTMLTableCellElement>('convColName').textContent = t(lang, 'colConvName');
  el<HTMLTableCellElement>('convColCalls').textContent = t(lang, 'colCalls');

  el<HTMLSpanElement>('detailsTitle').textContent = t(lang, 'detailsTitle');
  el<HTMLTableCellElement>('colTime').textContent = t(lang, 'colTime');
  el<HTMLTableCellElement>('colConv').textContent = t(lang, 'colConv');
  el<HTMLTableCellElement>('colTask').textContent = t(lang, 'colTask');
  el<HTMLTableCellElement>('colModel').textContent = t(lang, 'colModel');
  el<HTMLTableCellElement>('colStatus').textContent = t(lang, 'colStatus');
  el<HTMLTableCellElement>('colTokens').textContent = t(lang, 'colTokens');
  el<HTMLTableCellElement>('colPrice').textContent = t(lang, 'colPrice');
  el<HTMLTableCellElement>('colDuration').textContent = t(lang, 'colDuration');

  el<HTMLSpanElement>('modelsTitle').textContent = t(lang, 'modelsTitle');
  el<HTMLSpanElement>('policyTitle').textContent = t(lang, 'policyTitle');
  el<HTMLButtonElement>('openCustomPolicyBtn').textContent = t(
    lang,
    currentState?.policy?.intensity === 'custom' ? 'btnCustomizePolicyActive' : 'btnCustomizePolicy',
  );
  el<HTMLHeadingElement>('policyModalTitle').textContent = t(lang, 'policyModalTitle');
  el<HTMLButtonElement>('policyModalCloseBtn').textContent = t(lang, 'btnClose');
  el<HTMLButtonElement>('policyModalCancelBtn').textContent = t(lang, 'btnCancel');
  el<HTMLButtonElement>('delegateModeAutoBtn').textContent = t(lang, 'delegateModeAuto');
  el<HTMLButtonElement>('delegateModeThresholdBtn').textContent = t(lang, 'delegateModeThreshold');
  el<HTMLLabelElement>('lblMinLines').textContent = t(lang, 'lblMinLines');
  el<HTMLLabelElement>('lblMinFiles').textContent = t(lang, 'lblMinFiles');
  el<HTMLLabelElement>('lblMinSteps').textContent = t(lang, 'lblMinSteps');
  el<HTMLLabelElement>('lblMaxTurns').textContent = t(lang, 'lblMaxTurns');
  el<HTMLLabelElement>('lblContextLoad').textContent = t(lang, 'lblContextLoad');
  el<HTMLLabelElement>('lblDailyCalls').textContent = t(lang, 'lblDailyCalls');
  el<HTMLLabelElement>('lblMaxDuration').textContent = t(lang, 'lblMaxDuration');
  el<HTMLLabelElement>('lblIdleTimeout').textContent = t(lang, 'lblIdleTimeout');
  el<HTMLLabelElement>('lblDailyQuota').textContent = t(lang, 'lblDailyQuota');
  el<HTMLButtonElement>('dailyQuotaModeBtn').textContent = t(
    lang,
    quotaMode === 'cost' ? 'quotaModeCost' : 'quotaModeTokens',
  );
  el<HTMLSpanElement>('lblAllowedModes').textContent = t(lang, 'lblAllowedModes');
  el<HTMLSpanElement>('lblModeFollowPrimary').textContent = t(lang, 'modeFollowPrimary');
  el<HTMLSpanElement>('lblModeReadOnly').textContent = t(lang, 'modeReadOnly');
  el<HTMLSpanElement>('lblModeWorkspaceWrite').textContent = t(lang, 'modeWorkspaceWrite');
  el<HTMLSpanElement>('lblModeDangerFull').textContent = t(lang, 'modeDangerFull');

  el<HTMLButtonElement>('savePolicyBtn').textContent = t(lang, 'btnSavePolicy');

  // Settings Modal labels
  el<HTMLHeadingElement>('settingsModalTitle').textContent = t(lang, 'settingsModalTitle');
  el<HTMLButtonElement>('settingsModalCloseBtn').textContent = t(lang, 'btnClose');
  el<HTMLSpanElement>('lblPluginSwitch').textContent = t(lang, 'lblPluginSwitch');
  el<HTMLDivElement>('lblPluginSwitchHint').textContent = t(lang, 'lblPluginSwitchHint');
  el<HTMLLabelElement>('lblLanguage').textContent = t(lang, 'lblLanguage');
  el<HTMLSpanElement>('lblAutoRefresh').textContent = t(lang, 'lblAutoRefresh');
  el<HTMLLabelElement>('lblRefreshSec').textContent = t(lang, 'lblRefreshSec');
  el<HTMLSpanElement>('lblShowDetails').textContent = t(lang, 'lblShowDetails');
  el<HTMLSpanElement>('lblDebugMode').textContent = t(lang, 'lblDebugShort');
  el<HTMLButtonElement>('openDebugLogBtn').textContent = t(lang, 'btnOpenDebugLog');
  el<HTMLSpanElement>('lblEnvTest').textContent = t(lang, 'lblEnvTest');
  el<HTMLButtonElement>('runEnvTestBtn').textContent = t(lang, 'btnRunEnvTestShort');
  el<HTMLSpanElement>('lblLiveTest').textContent = t(lang, 'lblLiveTest');
  el<HTMLButtonElement>('runLiveTestBtn').textContent = t(lang, 'btnRunLiveTest');
  el<HTMLSpanElement>('lblSyncPricing').textContent = t(lang, 'lblSyncPricing');
  el<HTMLButtonElement>('syncPricingBtn').textContent = t(lang, 'btnSyncPricing');
  el<HTMLSpanElement>('lblConfigFile').textContent = t(lang, 'lblConfigShort');
  el<HTMLButtonElement>('openConfigBtn').textContent = t(lang, 'btnOpenConfigShort');
  el<HTMLButtonElement>('settingsModalCancelBtn').textContent = t(lang, 'btnCancel');
  el<HTMLButtonElement>('settingsModalSaveBtn').textContent = t(lang, 'btnSaveSettings');

  // API Modal labels
  el<HTMLButtonElement>('apiModalCloseBtn').textContent = t(lang, 'btnClose');
  el<HTMLButtonElement>('modeTabPreset').textContent = t(lang, 'modePreset');
  el<HTMLButtonElement>('modeTabCustom').textContent = t(lang, 'modeCustom');
  el<HTMLLabelElement>('lblVendor').textContent = t(lang, 'lblVendor');
  el<HTMLLabelElement>('lblModelId').textContent = t(lang, 'lblModelId');
  el<HTMLLabelElement>('lblLabelNote').textContent = t(lang, 'lblLabelNote');
  el<HTMLLabelElement>('lblSecretKeep').textContent = t(lang, 'lblSecretKeep');
  el<HTMLLabelElement>('lblProviderId').textContent = t(lang, 'lblProviderId');
  el<HTMLLabelElement>('lblCustomLabel').textContent = t(lang, 'lblLabelNote');
  el<HTMLLabelElement>('lblCustomModel').textContent = t(lang, 'lblModelId');
  el<HTMLLabelElement>('lblProtocol').textContent = t(lang, 'lblProtocol');
  el<HTMLLabelElement>('lblBaseUrl').textContent = t(lang, 'lblBaseUrl');
  el<HTMLLabelElement>('lblCliCmd').textContent = t(lang, 'lblCliCmd');
  el<HTMLLabelElement>('lblCustomSecret').textContent = t(lang, 'lblCustomSecret');
  el<HTMLSpanElement>('lblPriceOverride').textContent = t(lang, 'lblPriceOverride');
  el<HTMLLabelElement>('lblPriceIn').textContent = t(lang, 'lblPriceIn');
  el<HTMLLabelElement>('lblPriceCache').textContent = t(lang, 'lblPriceCache');
  el<HTMLLabelElement>('lblPriceOut').textContent = t(lang, 'lblPriceOut');
  el<HTMLButtonElement>('apiModalDeleteBtn').textContent = t(lang, 'btnDelete');
  el<HTMLButtonElement>('apiModalCancelBtn').textContent = t(lang, 'btnCancel');
  el<HTMLButtonElement>('apiModalSaveBtn').textContent = t(lang, 'btnSave');
  populateApiModalSelects(lang);

  // Help Modal labels
  el<HTMLHeadingElement>('helpModalTitle').textContent = t(lang, 'helpModalTitle');
  el<HTMLLabelElement>('helpHostLabel').textContent = t(lang, 'helpHostLabel');
  el<HTMLButtonElement>('helpCopyBtn').textContent = t(lang, 'btnCopy');
  el<HTMLButtonElement>('helpModalCloseBtn').textContent = t(lang, 'btnClose');
  if (!localizedToastRenderers.has('helpModalToast')) {
    el<HTMLDivElement>('helpModalToast').textContent = t(lang, 'helpModalHint');
  }

  for (const renderToast of localizedToastRenderers.values()) {
    renderToast();
  }
}

function renderHeaderAndMetrics(state: DashboardState): void {
  const { policy, usage, doctor, pricing } = state;
  const cur = pricing.display_currency || state.settings.ui.display_currency || 'CNY';

  const banner = el<HTMLDivElement>('alertBanner');
  if (!policy.enabled) {
    banner.textContent = t(currentLang, 'bannerDisabled');
    banner.className = 'banner show';
  } else if (!doctor.ready) {
    banner.textContent = doctor.next_step || t(currentLang, 'bannerNotReady');
    banner.className = 'banner show';
  } else {
    banner.className = 'banner';
  }

  const intKeyMap: Record<string, keyof typeof LOCALES['zh-CN']> = {
    conservative: 'intensityConservative',
    balanced: 'intensityBalanced',
    aggressive: 'intensityAggressive',
    custom: 'intensityCustom',
  };
  const intLabel = intKeyMap[policy.intensity] ? t(currentLang, intKeyMap[policy.intensity]) : policy.intensity;

  const { today, all_time } = usage;
  const isTok = activeMetric === 'tokens';
  const limitMode = policy.daily_limit_mode === 'tokens' ? 'tokens' : 'cost';

  // Card 1: Today Cost / Usage + currency chip
  el<HTMLSpanElement>('todayLabel').textContent = t(currentLang, isTok ? 'todayUsage' : 'todayCost');
  el<HTMLButtonElement>('currencyToggleBtn').textContent = cur;
  el<HTMLDivElement>('todayMainVal').textContent = fmtSelectedMetric(today, cur);
  el<HTMLDivElement>('todaySubVal').textContent = t(currentLang, 'subCallsSteps', { calls: today.calls, steps: today.steps });

  const effTokens = Number(today.effective_tokens ?? (today.input_tokens + today.output_tokens));
  const primaryRatio = limitMode === 'cost'
    ? (policy.daily_cost_limit_cny > 0 ? today.cost_cny / policy.daily_cost_limit_cny : 0)
    : (policy.daily_token_limit > 0 ? effTokens / policy.daily_token_limit : 0);
  const callRatio = policy.daily_call_limit > 0 ? today.calls / policy.daily_call_limit : 0;
  const pct = Math.min(100, Math.round(Math.max(primaryRatio, callRatio) * 100));
  const bar = el<HTMLDivElement>('tokenProgress');
  bar.style.width = `${pct}%`;
  bar.className = pct >= 95 ? 'progress-fill danger' : pct >= 75 ? 'progress-fill warn' : 'progress-fill';

  // Card 2: Current Status + Active Model (or No API Configured)
  const statusMain = el<HTMLDivElement>('statusMainVal');
  if (!policy.enabled) {
    statusMain.textContent = t(currentLang, 'statusEnabledOff');
    statusMain.className = 'metric-value danger';
  } else if (doctor.ready) {
    statusMain.textContent = t(currentLang, 'statusReady');
    statusMain.className = 'metric-value ok';
  } else {
    statusMain.textContent = t(currentLang, 'statusNotReadyShort');
    statusMain.className = 'metric-value warn';
  }
  const hasApi = state.providers.length > 0 && Boolean(doctor.active_model);
  el<HTMLDivElement>('statusSubVal').textContent = hasApi
    ? doctor.active_model
    : t(currentLang, 'noApiConfigured');

  // Card 3: Remaining Configured Quota (only active daily_limit_mode is enforced & shown)
  const quotaMain = el<HTMLDivElement>('quotaMainVal');
  if (limitMode === 'tokens') {
    if (policy.daily_token_limit > 0) {
      const remTok = Math.max(0, policy.daily_token_limit - effTokens);
      quotaMain.textContent = `${fmtCompact(remTok)} tokens`;
    } else if (policy.daily_call_limit > 0) {
      const remCalls = Math.max(0, policy.daily_call_limit - today.calls);
      quotaMain.textContent = t(currentLang, 'quotaCallsLeft', { n: remCalls });
    } else {
      quotaMain.textContent = t(currentLang, 'quotaUnlimited');
    }
  } else if (policy.daily_cost_limit_cny > 0) {
    const remCny = Math.max(0, policy.daily_cost_limit_cny - today.cost_cny);
    const rate = pricing.usd_to_cny || 6.7;
    quotaMain.textContent = fmtMoney(remCny, remCny / rate, cur);
  } else if (policy.daily_call_limit > 0) {
    const remCalls = Math.max(0, policy.daily_call_limit - today.calls);
    quotaMain.textContent = t(currentLang, 'quotaCallsLeft', { n: remCalls });
  } else {
    quotaMain.textContent = t(currentLang, 'quotaUnlimited');
  }
  el<HTMLDivElement>('quotaSubVal').textContent = t(currentLang, 'intensityLabel', { intensity: intLabel });

  // Card 4: Cumulative Subagent Tokens + Estimated % Primary Agent Tokens Saved
  const totalTokEl = el<HTMLDivElement>('totalTokMainVal');
  totalTokEl.textContent = `${fmtCompact(all_time.total_tokens)} tokens`;
  const allEff = Number(all_time.effective_tokens ?? (all_time.input_tokens + all_time.output_tokens));
  const hitRate = Number(all_time.cache_hit_rate_pct ?? (
    (all_time.input_tokens + all_time.cache_read_tokens) > 0
      ? Math.round((all_time.cache_read_tokens / (all_time.input_tokens + all_time.cache_read_tokens)) * 1000) / 10
      : 0
  ));
  totalTokEl.title = t(currentLang, 'totalTokTooltip', {
    eff: fmtCompact(allEff),
    cache: fmtCompact(all_time.cache_read_tokens),
    hit: hitRate.toFixed(1),
  });
  const savedPct = all_time.output_tokens > 0
    ? Math.min(99, Math.round((all_time.estimated_saved_main_output_tokens / all_time.output_tokens) * 100))
    : 0;
  el<HTMLDivElement>('totalTokSubVal').textContent = t(currentLang, 'subSavedPct', { pct: savedPct });
}

function renderUnifiedHeatmap(state: DashboardState): void {
  const cur = state.pricing.display_currency || 'CNY';
  const calView = el<HTMLDivElement>('calendarView');
  const tileView = el<HTMLDivElement>('tileHeatView');
  const detail = el<HTMLSpanElement>('heatDetail');

  let selectedBucket: UsageBucket | null = null;

  if (activePeriod === 'day') {
    calView.style.display = 'flex';
    tileView.style.display = 'none';
    const days = state.usage.by_day || [];
    const todayDate = state.usage.today?.date || '';
    if (!selectedKeys.day) selectedKeys.day = todayDate;

    const maxVal = Math.max(
      activeMetric === 'tokens' ? 1 : 0.0001,
      ...days.filter((d) => !d.future).map((d) => metricNumeric(d, cur)),
    );

    const cellsBox = el<HTMLDivElement>('calendarCells');
    cellsBox.innerHTML = '';

    const monthsBox = el<HTMLDivElement>('calMonths');
    monthsBox.innerHTML = '';
    const monthNames = LOCALES[currentLang].months;
    const totalCols = Math.ceil(days.length / 7);
    for (let col = 0; col < totalCols; col++) {
      const colDays = days.slice(col * 7, col * 7 + 7);
      let monthText = '';
      const firstOfMonth = colDays.find((d) => (d.date || '').endsWith('-01'));
      const refDay = firstOfMonth || (col === 0 ? colDays[0] : undefined);
      if (refDay?.date) {
        const parts = refDay.date.split('-');
        const mIdx = Number(parts[1]) - 1;
        if (mIdx >= 0 && mIdx < 12) monthText = monthNames[mIdx] || '';
      }
      const sp = document.createElement('span');
      sp.className = 'cal-month-lbl';
      sp.textContent = monthText;
      monthsBox.appendChild(sp);
    }

    for (const day of days) {
      const key = day.date || day.label || '';
      const dispDate = fmtDateYYMMDD(key);
      const val = metricNumeric(day, cur);
      const lvl = day.future ? 0 : heatLevel(val, maxVal);
      const cell = document.createElement('button');
      cell.type = 'button';
      const cls = ['cal-cell', `lvl-${lvl}`];
      if (day.future) cls.push('future');
      if (key === todayDate) cls.push('today');
      if (key === selectedKeys.day) {
        cls.push('selected');
        selectedBucket = day;
      }
      cell.className = cls.join(' ');
      cell.title = t(currentLang, 'heatSummary', { label: dispDate, calls: day.calls, val: fmtSelectedMetric(day, cur) });
      if (!day.future) {
        cell.addEventListener('click', () => {
          selectedKeys.day = key;
          renderUnifiedHeatmap(state);
        });
      }
      cellsBox.appendChild(cell);
    }
  } else {
    calView.style.display = 'none';
    tileView.style.display = 'grid';
    const list = activePeriod === 'week' ? (state.usage.by_week || []) : (state.usage.by_month || []);
    const currentKey = activePeriod === 'week'
      ? (state.usage.this_week?.week || '')
      : (state.usage.this_month?.month || '');

    if (!selectedKeys[activePeriod] && list.length > 0) {
      selectedKeys[activePeriod] = currentKey || (list[list.length - 1].label || '');
    }

    const maxVal = Math.max(
      activeMetric === 'tokens' ? 1 : 0.0001,
      ...list.map((item) => metricNumeric(item, cur)),
    );

    tileView.innerHTML = '';
    for (const item of list) {
      const key = item.label || item.week || item.month || '';
      const dispLabel = activePeriod === 'week'
        ? fmtWeekRange(item, true)
        : fmtDateYYMMDD(key);
      const val = metricNumeric(item, cur);
      const lvl = heatLevel(val, maxVal);

      const tile = document.createElement('button');
      tile.type = 'button';
      const cls = ['heat-tile', `lvl-${lvl}`];
      if (key === currentKey) cls.push('today');
      if (key === selectedKeys[activePeriod]) {
        cls.push('selected');
        selectedBucket = item;
      }
      tile.className = cls.join(' ');
      tile.title = t(currentLang, 'heatSummary', { label: dispLabel, calls: item.calls, val: fmtSelectedMetric(item, cur) });

      const lbl = document.createElement('span');
      lbl.className = 'heat-tile-label mono';
      lbl.textContent = activePeriod === 'week' ? fmtWeekRange(item, false) : dispLabel;

      const valEl = document.createElement('span');
      valEl.className = 'heat-tile-val mono';
      valEl.textContent = activeMetric === 'tokens'
        ? fmtCompact(item.total_tokens)
        : fmtMoney(item.cost_cny, item.cost_usd, cur);

      tile.append(lbl, valEl);
      tile.addEventListener('click', () => {
        selectedKeys[activePeriod] = key;
        renderUnifiedHeatmap(state);
      });
      tileView.appendChild(tile);
    }
  }

  if (selectedBucket) {
    const rawLbl = selectedBucket.date || selectedBucket.label || '';
    const dispLbl = activePeriod === 'week' ? fmtWeekRange(selectedBucket, true) : fmtDateYYMMDD(rawLbl);
    detail.textContent = t(currentLang, 'heatSummary', {
      label: dispLbl,
      calls: selectedBucket.calls,
      val: fmtSelectedMetric(selectedBucket, cur),
    });
  } else {
    detail.textContent = t(currentLang, 'heatClickHint');
  }
}

function renderConversationAndDetails(state: DashboardState): void {
  const cur = state.pricing.display_currency || 'CNY';

  el<HTMLTableCellElement>('convColAvg').textContent = t(currentLang, activeMetric === 'tokens' ? 'colAvgTokens' : 'colAvgCost');
  el<HTMLTableCellElement>('convColTotal').textContent = t(currentLang, activeMetric === 'tokens' ? 'colTotalTokens' : 'colTotalCost');

  const convBody = el<HTMLTableSectionElement>('convTableBody');
  convBody.innerHTML = '';
  const convs = state.usage.by_conversation || [];
  if (convs.length === 0) {
    convBody.innerHTML = `<tr><td colspan="4" class="empty-state">${t(currentLang, 'emptyConv')}</td></tr>`;
  } else {
    for (const c of convs) {
      const tr = document.createElement('tr');
      const avgVal = activeMetric === 'tokens'
        ? fmtCompact(Math.round(c.total_tokens / Math.max(1, c.calls)))
        : fmtMoney(c.avg_cost_cny, c.avg_cost_usd, cur);
      const totVal = activeMetric === 'tokens'
        ? fmtCompact(c.total_tokens)
        : fmtMoney(c.cost_cny, c.cost_usd, cur);

      const cells = [c.conversation_label || c.conversation_id, String(c.calls), avgVal, totVal];
      cells.forEach((txt, idx) => {
        const td = document.createElement('td');
        if (idx >= 1) td.className = 'mono';
        td.textContent = txt;
        tr.appendChild(td);
      });
      convBody.appendChild(tr);
    }
  }

  const showDetails = Boolean(state.settings?.ui?.show_call_details && state.debug_enabled);
  const detailsCard = el<HTMLDivElement>('detailsCard');
  const recBody = el<HTMLTableSectionElement>('recentTableBody');

  if (!showDetails) {
    detailsCard.style.display = 'none';
    recBody.innerHTML = '';
    return;
  }

  detailsCard.style.display = 'block';
  const recent = state.usage.recent || [];
  el<HTMLSpanElement>('debugHint').textContent = t(currentLang, 'detailsOpenHint', { count: recent.length });
  recBody.innerHTML = '';
  if (recent.length === 0) {
    recBody.innerHTML = `<tr><td colspan="8" class="empty-state">${t(currentLang, 'emptyDetails')}</td></tr>`;
  } else {
    for (const item of recent) {
      const tr = document.createElement('tr');
      const statusBase = item.status === 'ok'
        ? t(currentLang, 'statusOk')
        : item.status === 'timeout'
          ? t(currentLang, 'statusTimeout')
          : item.status === 'cancelled'
            ? t(currentLang, 'statusCancelled')
            : t(currentLang, 'statusError');
      const statusLabel = item.status !== 'ok' && item.error_code
        ? `${statusBase} (${item.error_code})`
        : statusBase;
      const modelLabel = item.model || item.provider_id;
      const cells = [
        fmtDateTimeYYMMDD(item.timestamp),
        item.conversation_label || '-',
        item.task_name || '-',
        modelLabel,
        statusLabel,
        fmtCompact(item.usage?.total_tokens || 0),
        fmtMoney(item.cost?.total_cost_cny || 0, item.cost?.total_cost_usd || 0, cur),
        `${Number(item.duration_sec || 0).toFixed(1)}s`,
      ];
      cells.forEach((txt, idx) => {
        const td = document.createElement('td');
        if (idx === 0 || idx >= 5) td.className = 'mono';
        if (idx === 2 && item.log_file) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'log-link-btn';
          btn.textContent = txt;
          btn.title = t(currentLang, 'openRunLogHint');
          btn.addEventListener('click', () => void openRunLogFromDetails(item));
          td.appendChild(btn);
        } else {
          if (idx === 3 && item.failover_from) {
            td.title = t(currentLang, 'failoverHint', { src: item.failover_from });
          }
          if (idx === 4) {
            td.style.color = item.status === 'ok'
              ? 'var(--success)'
              : (item.status === 'timeout' || item.status === 'cancelled')
                ? 'var(--warning)'
                : 'var(--danger)';
            td.style.fontWeight = '600';
            if (item.error_code) td.title = item.error_code;
          }
          td.textContent = txt;
        }
        tr.appendChild(td);
      });
      recBody.appendChild(tr);
    }
  }
}

function renderModelManagement(state: DashboardState): void {
  const grid = el<HTMLDivElement>('modelGrid');
  grid.innerHTML = '';
  const cur = state.pricing.display_currency || 'CNY';

  const statsByProvider = new Map<string, { calls: number; cost_cny: number; cost_usd: number }>();
  for (const row of state.usage.by_provider || []) {
    const prev = statsByProvider.get(row.provider_id) || { calls: 0, cost_cny: 0, cost_usd: 0 };
    statsByProvider.set(row.provider_id, {
      calls: prev.calls + (row.calls || 0),
      cost_cny: prev.cost_cny + (row.cost_cny || 0),
      cost_usd: prev.cost_usd + (row.cost_usd || 0),
    });
  }

  for (const prov of state.providers) {
    const card = document.createElement('div');
    card.className = `model-card ${prov.active ? 'active' : ''}`;
    const targetInfo = prov.health?.base_url || prov.base_url || prov.health?.binary || prov.command || 'local';
    const isReady = prov.health?.ready !== false;
    const readyTxt = isReady ? 'ready' : 'not-ready';
    card.title = `[${prov.adapter}] ${targetInfo} · ${readyTxt}`;

    const head = document.createElement('div');
    head.className = 'model-card-head';
    const titleRow = document.createElement('div');
    titleRow.className = 'model-card-title-row';
    const dot = document.createElement('span');
    dot.className = `ready-dot ${isReady ? 'ok' : 'warn'}`;
    const nameEl = document.createElement('div');
    nameEl.className = 'model-card-name';
    nameEl.textContent = prov.model || prov.id;
    titleRow.append(dot, nameEl);

    const subEl = document.createElement('div');
    subEl.className = 'model-card-sub';
    const baseSub = prov.label || prov.id;
    const pStats = statsByProvider.get(prov.id);
    if (!isReady && prov.api_key_configured === false) {
      subEl.textContent = `${baseSub} · ${t(currentLang, 'cardKeyMissing')}`;
    } else if (pStats && pStats.calls > 0) {
      subEl.textContent = `${baseSub} · ${t(currentLang, 'cardProviderStats', {
        calls: pStats.calls,
        cost: fmtMoney(pStats.cost_cny, pStats.cost_usd, cur),
      })}`;
    } else {
      subEl.textContent = baseSub;
    }
    head.append(titleRow, subEl);

    const foot = document.createElement('div');
    foot.className = 'model-card-foot';

    const actionsWrap = document.createElement('div');
    actionsWrap.className = 'model-card-actions';

    const statePill = document.createElement('button');
    statePill.type = 'button';
    statePill.className = `state-pill ${prov.active ? 'active' : ''}`;
    statePill.textContent = t(currentLang, prov.active ? 'pillActive' : 'pillActivate');
    if (!prov.active) {
      statePill.addEventListener('click', () => void switchProvider(prov.id));
    }
    actionsWrap.appendChild(statePill);

    const isFallback = Boolean(state.fallback_provider && state.fallback_provider === prov.id);
    if (!prov.active || isFallback) {
      const fbPill = document.createElement('button');
      fbPill.type = 'button';
      fbPill.className = `state-pill ${isFallback ? 'fallback-active' : ''}`;
      fbPill.textContent = t(currentLang, isFallback ? 'pillFallbackActive' : 'pillFallbackSet');
      fbPill.addEventListener('click', () => void toggleFallbackProvider(prov.id, prov.model || prov.id, isFallback));
      actionsWrap.appendChild(fbPill);
    }

    const editBtn = document.createElement('button');
    editBtn.type = 'button';
    editBtn.className = 'btn sm';
    editBtn.textContent = t(currentLang, 'btnEdit');
    editBtn.addEventListener('click', () => openApiModal(prov));

    foot.append(actionsWrap, editBtn);
    card.append(head, foot);
    grid.appendChild(card);
  }

  const addCard = document.createElement('button');
  addCard.type = 'button';
  addCard.className = 'add-model-card';
  addCard.textContent = t(currentLang, 'btnAddApi');
  addCard.addEventListener('click', () => openApiModal(null));
  grid.appendChild(addCard);

  const routingBar = el<HTMLDivElement>('roleRoutingBar');
  const roleKeys = Object.keys(state.roles || {});
  if (roleKeys.length > 0 && state.providers.length > 0) {
    routingBar.style.display = 'grid';
    routingBar.innerHTML = '';
    const roleMap = state.role_providers || {};
    for (const roleKey of roleKeys) {
      const item = document.createElement('div');
      item.className = 'role-route-item';
      const lbl = document.createElement('label');
      lbl.textContent = `${t(currentLang, 'roleRoutingTitle')} · ${roleKey}`;
      const sel = document.createElement('select');
      const defOpt = document.createElement('option');
      defOpt.value = '';
      defOpt.textContent = t(currentLang, 'roleFollowActive');
      sel.appendChild(defOpt);
      for (const prov of state.providers) {
        const opt = document.createElement('option');
        opt.value = prov.id;
        opt.textContent = `${prov.model || prov.id} (${prov.id})`;
        sel.appendChild(opt);
      }
      sel.value = roleMap[roleKey] || '';
      sel.addEventListener('change', () => void updateRoleProvider(roleKey, sel.value));
      item.append(lbl, sel);
      routingBar.appendChild(item);
    }
  } else {
    routingBar.style.display = 'none';
    routingBar.innerHTML = '';
  }
}

function presetLocalizedMeta(key: string, fallback: { label: string; description: string }): { label: string; description: string } {
  const map: Record<string, [keyof typeof LOCALES['zh-CN'], keyof typeof LOCALES['zh-CN']]> = {
    conservative: ['presetConservativeLabel', 'presetConservativeDesc'],
    balanced: ['presetBalancedLabel', 'presetBalancedDesc'],
    aggressive: ['presetAggressiveLabel', 'presetAggressiveDesc'],
  };
  const keys = map[key];
  if (!keys) return fallback;
  return {
    label: t(currentLang, keys[0]),
    description: t(currentLang, keys[1]),
  };
}

function renderPolicyForm(state: DashboardState): void {
  const { policy, presets } = state;
  const presetGrid = el<HTMLDivElement>('presetGrid');
  presetGrid.innerHTML = '';

  for (const [key, rawMeta] of Object.entries(presets)) {
    const meta = presetLocalizedMeta(key, rawMeta);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `preset-card ${policy.intensity === key ? 'active' : ''}`;

    const topEl = document.createElement('div');
    topEl.className = 'card-top';
    const labelSpan = document.createElement('span');
    labelSpan.textContent = meta.label;
    const statusSpan = document.createElement('span');
    statusSpan.textContent = policy.intensity === key ? t(currentLang, 'presetCurrent') : '';
    topEl.append(labelSpan, statusSpan);

    const descEl = document.createElement('div');
    descEl.className = 'metric-sub';
    descEl.textContent = meta.description;

    btn.append(topEl, descEl);
    btn.addEventListener('click', () => void applyPreset(key));
    presetGrid.appendChild(btn);
  }

  const customBtn = el<HTMLButtonElement>('openCustomPolicyBtn');
  const isCustom = policy.intensity === 'custom';
  customBtn.className = isCustom ? 'btn sm primary' : 'btn sm';
  customBtn.textContent = t(currentLang, isCustom ? 'btnCustomizePolicyActive' : 'btnCustomizePolicy');
}

const PRICE_BOUNDARY_CHARS = ['-', ':', '/', '.', '_', '@'];

function matchModelPriceEntry(model: string, models: Record<string, PricingModelEntry>): PricingModelEntry | null {
  const clean = (model || '').trim();
  if (clean && models[clean]) return models[clean];
  const lower = clean.toLowerCase();
  const entries = Object.entries(models).filter(([k]) => k !== '_default');
  for (const [k, v] of entries) {
    if (k.toLowerCase() === lower) return v;
  }
  const candidates = [lower];
  if (clean.includes('/')) {
    const tail = clean.slice(clean.lastIndexOf('/') + 1).trim().toLowerCase();
    if (tail) {
      for (const [k, v] of entries) {
        if (k.toLowerCase() === tail) return v;
      }
      candidates.push(tail);
    }
  }
  let bestKey = '';
  let bestVal: PricingModelEntry | null = null;
  for (const [k, v] of entries) {
    const kl = k.toLowerCase();
    for (const cand of candidates) {
      if (cand.startsWith(kl) && (cand.length === kl.length || PRICE_BOUNDARY_CHARS.includes(cand[kl.length]))) {
        if (k.length > bestKey.length) {
          bestKey = k;
          bestVal = v;
        }
        break;
      }
    }
  }
  return bestVal || models['_default'] || null;
}

function getActiveModelCnyPer1M(state: DashboardState): number {
  const models = state.pricing.models || {};
  const entry = matchModelPriceEntry(state.doctor.active_model, models);
  if (!entry) return 2.0;
  let blended = 0.6 * Number(entry.input_per_1m || 0) + 0.4 * Number(entry.output_per_1m || 0);
  if (entry.currency === 'USD') {
    blended *= Number(state.pricing.usd_to_cny || 6.7);
  }
  return blended > 0 ? blended : 2.0;
}

function findExactModelPriceEntry(model: string, models: Record<string, PricingModelEntry>): PricingModelEntry | null {
  const clean = (model || '').trim();
  if (!clean || clean === '_default') return null;
  if (models[clean]) return models[clean];
  const lower = clean.toLowerCase();
  for (const [k, v] of Object.entries(models)) {
    if (k !== '_default' && k.toLowerCase() === lower) return v;
  }
  return null;
}

function prefillPriceInputs(model: string, localFree = false): void {
  priceInputsDirty = false;
  const inEl = el<HTMLInputElement>('priceInputPer1M');
  const crEl = el<HTMLInputElement>('priceCachePer1M');
  const outEl = el<HTMLInputElement>('priceOutputPer1M');
  if (!currentState || localFree) {
    modalPriceCurrency = 'USD';
    inEl.value = '';
    crEl.value = '';
    outEl.value = '';
    inEl.placeholder = '0';
    crEl.placeholder = '0';
    outEl.placeholder = '0';
    return;
  }
  const models = currentState.pricing.models || {};
  const exact = findExactModelPriceEntry(model, models);
  const fallback = matchModelPriceEntry(model, models);
  modalPriceCurrency = exact?.currency === 'CNY' ? 'CNY' : 'USD';
  inEl.placeholder = String(fallback?.input_per_1m ?? '0.30');
  crEl.placeholder = String(fallback?.cache_read_per_1m ?? '0.03');
  outEl.placeholder = String(fallback?.output_per_1m ?? '1.20');
  if (exact) {
    inEl.value = String(exact.input_per_1m ?? '');
    crEl.value = String(exact.cache_read_per_1m ?? 0);
    outEl.value = String(exact.output_per_1m ?? '');
  } else {
    inEl.value = '';
    crEl.value = '';
    outEl.value = '';
  }
}

function syncQuotaInputUI(): void {
  const input = el<HTMLInputElement>('dailyQuotaInput');
  const btn = el<HTMLButtonElement>('dailyQuotaModeBtn');
  if (quotaMode === 'cost') {
    input.step = '0.5';
    input.max = '1000000';
    input.value = String(draftDailyCostLimit);
    btn.textContent = t(currentLang, 'quotaModeCost');
  } else {
    input.step = '10000';
    input.max = '1000000000';
    input.value = String(draftDailyTokenLimit);
    btn.textContent = t(currentLang, 'quotaModeTokens');
  }
}

function syncDelegationModeUI(): void {
  el<HTMLButtonElement>('delegateModeAutoBtn').classList.toggle('active', draftDelegationMode === 'auto');
  el<HTMLButtonElement>('delegateModeThresholdBtn').classList.toggle('active', draftDelegationMode === 'threshold');
  el<HTMLDivElement>('thresholdFieldsGroup').style.display = draftDelegationMode === 'threshold' ? 'grid' : 'none';
}

function resolvePermissionMode(policy: PolicyData): 'follow-primary' | 'read-only' | 'workspace-write' | 'danger-full-access' {
  if (
    policy.permission_mode === 'follow-primary'
    || policy.permission_mode === 'read-only'
    || policy.permission_mode === 'workspace-write'
    || policy.permission_mode === 'danger-full-access'
  ) {
    return policy.permission_mode;
  }
  const modes = policy.allowed_modes || [];
  if (modes.length === 1 && modes[0] === 'read-only') return 'read-only';
  if (!modes.includes('danger-full-access')) return 'workspace-write';
  return 'follow-primary';
}

function openPolicyModal(): void {
  if (!currentState) return;
  const { policy } = currentState;
  policyModalOpen = true;
  draftDelegationMode = policy.delegation_mode
    ? (policy.delegation_mode === 'threshold' ? 'threshold' : 'auto')
    : (policy.allow_auto_delegate ? 'auto' : 'threshold');
  syncDelegationModeUI();

  el<HTMLInputElement>('minLinesInput').value = String(policy.min_lines_threshold);
  el<HTMLInputElement>('minFilesInput').value = String(policy.min_files_threshold);
  el<HTMLInputElement>('minStepsInput').value = String(policy.min_steps_threshold);
  el<HTMLInputElement>('maxTurnsInput').value = String(policy.max_turns_per_task);
  el<HTMLInputElement>('contextLoadInput').value = String(policy.context_load_threshold_pct ?? 60);
  el<HTMLInputElement>('dailyCallLimitInput').value = String(policy.daily_call_limit);
  el<HTMLInputElement>('maxDurationInput').value = String(policy.max_call_duration_sec ?? 600);
  el<HTMLInputElement>('idleTimeoutInput').value = String(policy.idle_timeout_sec ?? 180);

  draftDailyTokenLimit = Number(policy.daily_token_limit) || 0;
  draftDailyCostLimit = Number(policy.daily_cost_limit_cny) || 0;
  quotaMode = policy.daily_limit_mode === 'tokens' ? 'tokens' : 'cost';
  syncQuotaInputUI();

  const permMode = resolvePermissionMode(policy);
  document.querySelectorAll<HTMLInputElement>('.mode-radio').forEach((rb) => {
    rb.checked = rb.value === permMode;
  });
  setToast('policyModalToast', '');
  el<HTMLDivElement>('policyModalBackdrop').classList.add('open');
}

function closePolicyModal(): void {
  policyModalOpen = false;
  el<HTMLDivElement>('policyModalBackdrop').classList.remove('open');
}

function syncPollingTimer(state: DashboardState): void {
  if (pollTimerId !== null) {
    window.clearInterval(pollTimerId);
    pollTimerId = null;
  }
  const ui = state.settings?.ui;
  if (ui && ui.auto_refresh_enabled) {
    const ms = Math.max(5, Math.min(300, Number(ui.refresh_interval_sec) || 15)) * 1000;
    pollTimerId = window.setInterval(() => {
      if (!document.hidden && !apiModalOpen && !helpModalOpen && !settingsModalOpen && !policyModalOpen) {
        void refreshState();
      }
    }, ms);
  }
}

function openSettingsModal(): void {
  if (!currentState) return;
  settingsModalOpen = true;
  const ui = currentState.settings.ui;
  el<HTMLInputElement>('settingPluginEnabledInput').checked = Boolean(currentState.policy.enabled);
  el<HTMLSelectElement>('settingLangSelect').value = normalizeLanguage(ui.language);
  el<HTMLInputElement>('settingAutoRefreshInput').checked = Boolean(ui.auto_refresh_enabled);
  el<HTMLInputElement>('settingRefreshSecInput').value = String(ui.refresh_interval_sec);
  el<HTMLInputElement>('settingShowDetailsInput').checked = Boolean(ui.show_call_details);
  el<HTMLInputElement>('settingDebugModeInput').checked = Boolean(ui.debug_mode);
  setToast('envTestResult', t(currentLang, 'envTestWait'));
  setToast('settingsModalToast', '');
  el<HTMLDivElement>('settingsModalBackdrop').classList.add('open');
}

function closeSettingsModal(): void {
  settingsModalOpen = false;
  el<HTMLDivElement>('settingsModalBackdrop').classList.remove('open');
}

async function saveSettingsModal(): Promise<void> {
  const payload = {
    language: el<HTMLSelectElement>('settingLangSelect').value,
    display_currency: currentState?.settings?.ui?.display_currency || 'CNY',
    auto_refresh_enabled: el<HTMLInputElement>('settingAutoRefreshInput').checked,
    refresh_interval_sec: Number(el<HTMLInputElement>('settingRefreshSecInput').value) || 15,
    show_call_details: el<HTMLInputElement>('settingShowDetailsInput').checked,
    debug_mode: el<HTMLInputElement>('settingDebugModeInput').checked,
  };
  const pluginEnabled = el<HTMLInputElement>('settingPluginEnabledInput').checked;
  setToast('settingsModalToast', t(currentLang, 'saving'));
  const data = await callAppTool<DashboardState>(
    'app_update_settings',
    { ui: payload, enabled: pluginEnabled },
    'settingsModalToast',
  );
  if (data) {
    renderAll(data);
    closeSettingsModal();
  }
}

async function runEnvTestInSettings(live = false): Promise<void> {
  const btn = el<HTMLButtonElement>(live ? 'runLiveTestBtn' : 'runEnvTestBtn');
  btn.disabled = true;
  if (live) {
    setToast('envTestResult', t(currentLang, 'liveTestRunning'));
  }
  try {
    const data = await callAppTool<DashboardState>('app_run_doctor', { live }, 'envTestResult');
    if (data) {
      renderAll(data);
      if (data.doctor.ready) {
        setToast(
          'envTestResult',
          t(currentLang, 'envTestPass', {
            provider: data.doctor.active_provider,
            model: data.doctor.active_model || '-',
          }),
          'ok',
        );
      } else {
        setToast(
          'envTestResult',
          t(currentLang, 'envTestFail', { msg: data.doctor.next_step || '-' }),
          'err',
        );
      }
    }
  } finally {
    btn.disabled = false;
  }
}

async function syncPricingInSettings(): Promise<void> {
  const btn = el<HTMLButtonElement>('syncPricingBtn');
  btn.disabled = true;
  setToast('envTestResult', t(currentLang, 'syncingPricing'));
  try {
    const data = await callAppTool<DashboardState>('app_sync_pricing', {}, 'envTestResult');
    if (data) {
      renderAll(data);
      const rate = Number(data.pricing?.usd_to_cny || 6.7).toFixed(4);
      setToast('envTestResult', t(currentLang, 'toastPricingSynced', { rate }), 'ok');
    }
  } finally {
    btn.disabled = false;
  }
}

async function openConfigFileFromSettings(): Promise<void> {
  if (!currentState) return;
  try {
    const res = await app.request(
      {
        method: 'com.google.antigravity/toggle-aux-pane',
        params: { tabType: 'fileView', uri: currentState.settings_uri },
      },
      { parse: (v: unknown) => v as { isError?: boolean } },
    );
    if (!res?.isError) {
      setToast('settingsModalToast', t(currentLang, 'toastConfigOpened', { path: currentState.settings_file }), 'ok');
      return;
    }
  } catch {
    // Fall back to OS opener tool on surfaces without aux_pane (e.g., global view)
  }

  const fallback = await callAppTool<{ settings_file: string }>('app_open_config_file', {}, 'settingsModalToast');
  if (fallback?.settings_file) {
    setToast('settingsModalToast', t(currentLang, 'toastConfigOpened', { path: fallback.settings_file }), 'ok');
  }
}

async function openRunLogFromDetails(item: RecentCall): Promise<void> {
  if (!item.log_file) return;
  if (item.log_uri) {
    try {
      const res = await app.request(
        {
          method: 'com.google.antigravity/toggle-aux-pane',
          params: { tabType: 'fileView', uri: item.log_uri },
        },
        { parse: (v: unknown) => v as { isError?: boolean } },
      );
      if (!res?.isError) {
        setLocalizedToast('policyToast', (lang) => t(lang, 'toastRunLogOpened'), 'ok');
        return;
      }
    } catch {
      // Fall back to OS opener tool
    }
  }
  const fallback = await callAppTool<{ log_file: string }>('app_open_run_log', { log_file: item.log_file }, 'policyToast');
  if (fallback?.log_file) {
    setLocalizedToast('policyToast', (lang) => t(lang, 'toastRunLogOpened'), 'ok');
  }
}

async function openDebugLogFromSettings(): Promise<void> {
  if (!currentState) return;
  if (currentState.debug_log_uri) {
    try {
      const res = await app.request(
        {
          method: 'com.google.antigravity/toggle-aux-pane',
          params: { tabType: 'fileView', uri: currentState.debug_log_uri },
        },
        { parse: (v: unknown) => v as { isError?: boolean } },
      );
      if (!res?.isError) {
        setToast(
          'settingsModalToast',
          t(currentLang, 'toastDebugLogOpened', { path: currentState.debug_log_file || '' }),
          'ok',
        );
        return;
      }
    } catch {
      // Fall back to OS opener tool
    }
  }

  const fallback = await callAppTool<{ debug_log_file: string }>('app_open_debug_log', {}, 'settingsModalToast');
  if (fallback?.debug_log_file) {
    setToast('settingsModalToast', t(currentLang, 'toastDebugLogOpened', { path: fallback.debug_log_file }), 'ok');
  }
}

function syncModalModeUI(): void {
  el<HTMLButtonElement>('modeTabPreset').classList.toggle('active', modalMode === 'preset');
  el<HTMLButtonElement>('modeTabCustom').classList.toggle('active', modalMode === 'custom');
  el<HTMLDivElement>('presetFormBox').style.display = modalMode === 'preset' ? 'flex' : 'none';
  el<HTMLDivElement>('customFormBox').style.display = modalMode === 'custom' ? 'flex' : 'none';
  syncCustomProtocolFields();
}

function syncCustomProtocolFields(): void {
  const adapter = el<HTMLSelectElement>('customAdapterSelect').value;
  el<HTMLDivElement>('customBaseUrlField').style.display = adapter === 'openai_compat' ? 'flex' : 'none';
  const isCli = adapter === 'claude_code' || adapter === 'codex_cli' || adapter === 'generic_cli';
  el<HTMLDivElement>('customCommandField').style.display = isCli ? 'flex' : 'none';
}

function syncPresetVendorSelection(fillModelAndLabel: boolean): void {
  if (!currentState) return;
  const vendor = el<HTMLSelectElement>('presetVendorSelect').value;
  const info = currentState.vendor_presets.find((v) => v.vendor === vendor);
  if (!info) return;
  el<HTMLSpanElement>('presetEnvBadge').textContent = info.api_key_env
    ? t(currentLang, 'envFixed', { env: info.api_key_env })
    : t(currentLang, 'envNone');
  el<HTMLSpanElement>('presetEndpointHint').textContent = info.base_url
    || (info.command ? t(currentLang, 'hintCli', { cmd: info.command }) : t(currentLang, 'hintLocal'));
  if (fillModelAndLabel) {
    el<HTMLInputElement>('presetModelInput').value = info.default_model;
    el<HTMLInputElement>('presetLabelInput').value = tDynamic(currentLang, `vendor_${info.vendor}`, info.label);
    prefillPriceInputs(info.default_model, info.vendor === 'ollama');
  }
}

function openApiModal(prov: ProviderItem | null): void {
  if (!currentState) return;
  apiModalOpen = true;
  modalEditId = prov ? prov.id : null;
  setToast('apiModalToast', '');

  populateApiModalSelects(currentLang);
  const vendorSel = el<HTMLSelectElement>('presetVendorSelect');
  const adapterSel = el<HTMLSelectElement>('customAdapterSelect');

  const delBtn = el<HTMLButtonElement>('apiModalDeleteBtn');
  if (prov) {
    el<HTMLHeadingElement>('apiModalTitle').textContent = t(currentLang, 'apiModalEdit', { name: prov.model || prov.id });
    delBtn.style.display = prov.active ? 'none' : 'inline-block';

    const matchedVendor = prov.vendor || currentState.vendor_presets.find((v) => v.vendor === prov.id)?.vendor;
    if ((prov.source === 'preset' || matchedVendor) && matchedVendor) {
      modalMode = 'preset';
      vendorSel.value = matchedVendor;
      vendorSel.disabled = true;
      syncPresetVendorSelection(false);
      el<HTMLInputElement>('presetModelInput').value = prov.model || '';
      el<HTMLInputElement>('presetLabelInput').value = prov.label || '';
      el<HTMLInputElement>('presetSecretInput').value = '';
    } else {
      modalMode = 'custom';
      el<HTMLInputElement>('customProvIdInput').value = prov.id;
      el<HTMLInputElement>('customProvIdInput').disabled = true;
      el<HTMLInputElement>('customLabelInput').value = prov.label || '';
      el<HTMLInputElement>('customModelInput').value = prov.model || '';
      adapterSel.value = prov.adapter || 'openai_compat';
      el<HTMLInputElement>('customBaseUrlInput').value = prov.base_url || '';
      el<HTMLInputElement>('customCommandInput').value = [prov.command, ...(prov.args_template || [])].filter(Boolean).join(' ');
      el<HTMLInputElement>('customSecretInput').value = '';
    }
    const isLocalFree = prov.vendor === 'ollama'
      || prov.id === 'ollama'
      || prov.id.startsWith('ollama-')
      || (prov.base_url || '').includes(':11434');
    prefillPriceInputs(prov.model || '', isLocalFree);
  } else {
    el<HTMLHeadingElement>('apiModalTitle').textContent = t(currentLang, 'apiModalAdd');
    delBtn.style.display = 'none';
    modalMode = 'preset';
    vendorSel.disabled = false;
    vendorSel.selectedIndex = 1 < vendorSel.options.length ? 1 : 0;
    syncPresetVendorSelection(true);
    el<HTMLInputElement>('presetSecretInput').value = '';

    el<HTMLInputElement>('customProvIdInput').value = '';
    el<HTMLInputElement>('customProvIdInput').disabled = false;
    el<HTMLInputElement>('customLabelInput').value = '';
    el<HTMLInputElement>('customModelInput').value = '';
    adapterSel.value = 'openai_compat';
    el<HTMLInputElement>('customBaseUrlInput').value = '';
    el<HTMLInputElement>('customCommandInput').value = '';
    el<HTMLInputElement>('customSecretInput').value = '';
  }

  syncModalModeUI();
  el<HTMLDivElement>('apiModalBackdrop').classList.add('open');
}

function closeApiModal(): void {
  apiModalOpen = false;
  modalEditId = null;
  el<HTMLDivElement>('apiModalBackdrop').classList.remove('open');
}

function openHelpModal(): void {
  if (!currentState) return;
  const hosts = currentState.mcp_exports?.hosts || {};
  const selector = el<HTMLSelectElement>('helpHostSelect');
  const previous = selector.value;
  selector.replaceChildren();
  for (const [hostKey, info] of Object.entries(hosts)) {
    const title = tDynamic(currentLang, `helpHost_${hostKey}_title`, info.title);
    selector.add(new Option(title, hostKey));
  }
  if (hosts[previous]) selector.value = previous;
  helpModalOpen = true;
  renderHelpConfig();
  el<HTMLDivElement>('helpModalBackdrop').classList.add('open');
  selector.focus();
}

function renderHelpConfig(): void {
  const host = el<HTMLSelectElement>('helpHostSelect').value;
  const info = currentState?.mcp_exports?.hosts[host];
  if (!info) return;
  el<HTMLDivElement>('helpHostNote').textContent = tDynamic(currentLang, `helpHost_${host}_note`, info.note);
  el<HTMLSpanElement>('helpConfigFormat').textContent = info.toml ? 'TOML' : 'JSON';
  el<HTMLPreElement>('helpConfigText').textContent = info.toml ?? JSON.stringify(info.config, null, 2);
  el<HTMLDivElement>('helpCliSection').hidden = !info.cli_example;
  el<HTMLPreElement>('helpCliText').textContent = info.cli_example ?? '';
  setToast('helpModalToast', t(currentLang, 'helpModalHint'));
}

async function copyHelpConfig(): Promise<void> {
  const selector = el<HTMLSelectElement>('helpHostSelect');
  const host = selector.value;
  const title = selector.selectedOptions[0]?.text ?? host;
  const block = el<HTMLPreElement>('helpConfigText');
  const text = block.textContent;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    if (helpModalOpen && selector.value === host) {
      setToast('helpModalToast', t(currentLang, 'toastCopied', { title }), 'ok');
    }
  } catch {
    // Embedded MCP Apps may deny clipboard access. Select only the configuration.
    if (!helpModalOpen || selector.value !== host) return;
    block.focus();
    window.getSelection()?.selectAllChildren(block);
    setToast('helpModalToast', t(currentLang, 'helpCopyManually'));
  }
}

function closeHelpModal(): void {
  helpModalOpen = false;
  el<HTMLDivElement>('helpModalBackdrop').classList.remove('open');
  el<HTMLButtonElement>('helpBtn').focus();
}

async function saveModalApi(): Promise<void> {
  if (!currentState) return;
  let providerId = '';
  let config: Record<string, unknown> = {};
  let apiKey = '';

  if (modalMode === 'preset') {
    const vendor = el<HTMLSelectElement>('presetVendorSelect').value;
    const preset = currentState.vendor_presets.find((v) => v.vendor === vendor);
    if (!preset) return;
    const model = el<HTMLInputElement>('presetModelInput').value.trim() || preset.default_model;
    const label = el<HTMLInputElement>('presetLabelInput').value.trim() || preset.label;
    apiKey = el<HTMLInputElement>('presetSecretInput').value.trim();

    if (modalEditId) {
      providerId = modalEditId;
    } else {
      const exists = new Set(currentState.providers.map((p) => p.id));
      providerId = vendor;
      if (exists.has(providerId)) {
        const suffix = model.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 18) || '2';
        providerId = `${vendor}-${suffix}`;
        let idx = 2;
        while (exists.has(providerId)) {
          providerId = `${vendor}-${idx++}`;
        }
      }
    }

    config = {
      source: 'preset',
      vendor,
      label,
      adapter: preset.adapter,
      model,
      api_key_env: preset.api_key_env,
      base_url: preset.base_url,
      command: preset.command,
      args_template: [],
    };
  } else {
    providerId = (modalEditId || el<HTMLInputElement>('customProvIdInput').value).trim().toLowerCase();
    if (!providerId) {
      setToast('apiModalToast', t(currentLang, 'errProviderIdRequired'), 'err');
      return;
    }
    const model = el<HTMLInputElement>('customModelInput').value.trim();
    if (!model) {
      setToast('apiModalToast', t(currentLang, 'errModelIdRequired'), 'err');
      return;
    }
    const adapter = el<HTMLSelectElement>('customAdapterSelect').value;
    const cmdParts = el<HTMLInputElement>('customCommandInput').value.trim().split(/\s+/).filter(Boolean);
    apiKey = el<HTMLInputElement>('customSecretInput').value.trim();

    config = {
      source: 'custom',
      vendor: '',
      label: el<HTMLInputElement>('customLabelInput').value.trim() || providerId,
      adapter,
      model,
      base_url: adapter === 'openai_compat' ? el<HTMLInputElement>('customBaseUrlInput').value.trim() : '',
      command: cmdParts[0] || '',
      args_template: cmdParts.slice(1),
    };
  }

  const rawIn = el<HTMLInputElement>('priceInputPer1M').value.trim();
  const rawCr = el<HTMLInputElement>('priceCachePer1M').value.trim();
  const rawOut = el<HTMLInputElement>('priceOutputPer1M').value.trim();
  const modelPrice = (priceInputsDirty && (rawIn !== '' || rawCr !== '' || rawOut !== ''))
    ? {
        currency: modalPriceCurrency,
        input_per_1m: rawIn !== '' ? Math.max(0, Number(rawIn)) : 0,
        cache_read_per_1m: rawCr !== '' ? Math.max(0, Number(rawCr)) : 0,
        output_per_1m: rawOut !== '' ? Math.max(0, Number(rawOut)) : 0,
      }
    : null;

  setToast('apiModalToast', t(currentLang, 'saving'));
  const data = await callAppTool<DashboardState>('app_upsert_provider', {
    provider_id: providerId,
    config,
    api_key: apiKey || null,
    model_price: modelPrice,
  }, 'apiModalToast');

  if (data) {
    renderAll(data);
    closeApiModal();
    const savedModel = String(config.model);
    setLocalizedToast('providerToast', (lang) => t(lang, 'toastSavedModel', { model: savedModel }), 'ok');
  }
}

function renderAll(state: DashboardState): void {
  currentState = state;
  currentLang = normalizeLanguage(state.settings?.ui?.language);
  applyStaticTranslations(currentLang);
  renderHeaderAndMetrics(state);
  renderUnifiedHeatmap(state);
  renderConversationAndDetails(state);
  renderModelManagement(state);
  renderPolicyForm(state);
  syncPollingTimer(state);
}

async function callAppTool<T>(
  name: string,
  args: Record<string, unknown> = {},
  toastTarget = 'policyToast',
): Promise<T | null> {
  if (busy) return null;
  busy = true;
  if (currentState?.settings?.ui?.debug_mode) {
    console.debug('[ZeroGOffload][DEBUG] callAppTool', name, args);
  }
  try {
    const res = await app.callServerTool({ name, arguments: args });
    if (res.isError) {
      const text = res.content?.map((c) => ('text' in c ? c.text : '')).join(' ') || t(currentLang, 'callFailed');
      if (currentState?.settings?.ui?.debug_mode) {
        console.debug('[ZeroGOffload][DEBUG] toolError', name, text);
      }
      setToast(toastTarget, text, 'err');
      return null;
    }
    return (res.structuredContent as T) || null;
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (currentState?.settings?.ui?.debug_mode) {
      console.debug('[ZeroGOffload][DEBUG] toolException', name, msg);
    }
    setToast(toastTarget, msg, 'err');
    return null;
  } finally {
    busy = false;
  }
}

async function refreshState(): Promise<void> {
  const data = await callAppTool<DashboardState>('app_get_dashboard_state');
  if (data) renderAll(data);
}

async function applyPreset(intensity: string): Promise<void> {
  const data = await callAppTool<DashboardState>('app_apply_preset', { intensity });
  if (data) {
    renderAll(data);
    const fallbackMeta = data.presets[intensity] || { label: intensity, description: '' };
    setLocalizedToast(
      'policyToast',
      (lang) => {
        const meta = presetLocalizedMeta(intensity, fallbackMeta);
        return t(lang, 'toastPresetApplied', { label: meta.label });
      },
      'ok',
    );
  }
}

async function savePolicy(): Promise<void> {
  const currentQuotaVal = Number(el<HTMLInputElement>('dailyQuotaInput').value) || 0;
  if (quotaMode === 'cost') {
    draftDailyCostLimit = currentQuotaVal;
  } else {
    draftDailyTokenLimit = currentQuotaVal;
  }
  const selectedRadio = document.querySelector<HTMLInputElement>('.mode-radio:checked');
  const permissionMode = (selectedRadio?.value || 'follow-primary') as PolicyData['permission_mode'];
  setToast('policyModalToast', t(currentLang, 'saving'));
  const cnyPer1M = currentState ? getActiveModelCnyPer1M(currentState) : 2.0;
  if (quotaMode === 'cost') {
    draftDailyCostLimit = Math.max(0, Number(currentQuotaVal));
    draftDailyTokenLimit = draftDailyCostLimit > 0
      ? Math.max(1000, Math.round((draftDailyCostLimit / cnyPer1M) * 1_000_000))
      : 0;
  } else {
    draftDailyTokenLimit = Math.max(0, Math.round(currentQuotaVal));
    draftDailyCostLimit = draftDailyTokenLimit > 0
      ? Math.max(0.01, Number(((draftDailyTokenLimit / 1_000_000) * cnyPer1M).toFixed(2)))
      : 0;
  }
  const data = await callAppTool<DashboardState>(
    'app_update_policy',
    {
      policy: {
        enabled: currentState ? Boolean(currentState.policy.enabled) : true,
        delegation_mode: draftDelegationMode,
        allow_auto_delegate: draftDelegationMode === 'auto',
        daily_limit_mode: quotaMode,
        context_load_threshold_pct: Number(el<HTMLInputElement>('contextLoadInput').value),
        min_lines_threshold: Number(el<HTMLInputElement>('minLinesInput').value),
        min_files_threshold: Number(el<HTMLInputElement>('minFilesInput').value),
        min_steps_threshold: Number(el<HTMLInputElement>('minStepsInput').value),
        max_turns_per_task: Number(el<HTMLInputElement>('maxTurnsInput').value),
        daily_call_limit: Number(el<HTMLInputElement>('dailyCallLimitInput').value),
        max_call_duration_sec: Number(el<HTMLInputElement>('maxDurationInput').value),
        idle_timeout_sec: Number(el<HTMLInputElement>('idleTimeoutInput').value),
        daily_token_limit: draftDailyTokenLimit,
        daily_cost_limit_cny: draftDailyCostLimit,
        permission_mode: permissionMode,
      },
    },
    'policyModalToast',
  );
  if (data) {
    renderAll(data);
    closePolicyModal();
    setLocalizedToast('policyToast', (lang) => t(lang, 'toastPolicySaved'), 'ok');
  }
}

async function switchProvider(providerId: string): Promise<void> {
  const data = await callAppTool<DashboardState>('app_set_active_provider', { provider_id: providerId }, 'providerToast');
  if (data) {
    renderAll(data);
    const activeModel = data.doctor.active_model || providerId;
    setLocalizedToast('providerToast', (lang) => t(lang, 'toastActivated', { model: activeModel }), 'ok');
  }
}

async function toggleFallbackProvider(providerId: string, modelLabel: string, currentlyFallback: boolean): Promise<void> {
  const nextId = currentlyFallback ? '' : providerId;
  const data = await callAppTool<DashboardState>('app_set_fallback_provider', { provider_id: nextId }, 'providerToast');
  if (data) {
    renderAll(data);
    setLocalizedToast(
      'providerToast',
      (lang) => (nextId ? t(lang, 'toastFallbackSet', { model: modelLabel }) : t(lang, 'toastFallbackCleared')),
      'ok',
    );
  }
}

async function updateRoleProvider(role: string, providerId: string): Promise<void> {
  const data = await callAppTool<DashboardState>(
    'app_set_role_provider',
    { role, provider_id: providerId },
    'providerToast',
  );
  if (data) {
    renderAll(data);
    setLocalizedToast('providerToast', (lang) => t(lang, 'toastRoleRouted', { role }), 'ok');
  }
}

async function removeProviderFromModal(): Promise<void> {
  if (!modalEditId) return;
  const target = modalEditId;
  const data = await callAppTool<DashboardState>('app_delete_provider', { provider_id: target }, 'apiModalToast');
  if (data) {
    renderAll(data);
    closeApiModal();
    setLocalizedToast('providerToast', (lang) => t(lang, 'toastDeletedModel', { id: target }), 'ok');
  }
}

function setupListeners(): void {
  document.querySelectorAll<HTMLButtonElement>('[data-period]').forEach((btn) => {
    btn.addEventListener('click', () => {
      activePeriod = btn.dataset.period as 'day' | 'week' | 'month';
      document.querySelectorAll('[data-period]').forEach((b) => b.classList.toggle('active', b === btn));
      if (currentState) renderUnifiedHeatmap(currentState);
    });
  });

  document.querySelectorAll<HTMLButtonElement>('[data-metric]').forEach((btn) => {
    btn.addEventListener('click', () => {
      activeMetric = btn.dataset.metric as 'cost' | 'tokens';
      document.querySelectorAll('[data-metric]').forEach((b) => b.classList.toggle('active', b === btn));
      if (currentState) {
        renderHeaderAndMetrics(currentState);
        renderUnifiedHeatmap(currentState);
        renderConversationAndDetails(currentState);
      }
    });
  });

  el<HTMLButtonElement>('refreshBtn').addEventListener('click', () => void refreshState());
  el<HTMLButtonElement>('settingsBtn').addEventListener('click', openSettingsModal);
  el<HTMLButtonElement>('helpBtn').addEventListener('click', openHelpModal);
  el<HTMLSelectElement>('helpHostSelect').addEventListener('change', renderHelpConfig);
  el<HTMLButtonElement>('helpCopyBtn').addEventListener('click', () => void copyHelpConfig());

  el<HTMLButtonElement>('currencyToggleBtn').addEventListener('click', () => {
    const cur = currentState?.pricing?.display_currency || currentState?.settings?.ui?.display_currency || 'CNY';
    const nextCur = cur === 'USD' ? 'CNY' : 'USD';
    void callAppTool<DashboardState>('app_set_display_currency', { display_currency: nextCur }).then((data) => {
      if (data) renderAll(data);
    });
  });

  // Custom Policy Modal listeners
  el<HTMLButtonElement>('openCustomPolicyBtn').addEventListener('click', openPolicyModal);
  el<HTMLButtonElement>('policyModalCloseBtn').addEventListener('click', closePolicyModal);
  el<HTMLButtonElement>('policyModalCancelBtn').addEventListener('click', closePolicyModal);
  el<HTMLDivElement>('policyModalBackdrop').addEventListener('click', (ev) => {
    if (ev.target === el<HTMLDivElement>('policyModalBackdrop')) closePolicyModal();
  });
  el<HTMLButtonElement>('delegateModeAutoBtn').addEventListener('click', () => {
    draftDelegationMode = 'auto';
    syncDelegationModeUI();
  });
  el<HTMLButtonElement>('delegateModeThresholdBtn').addEventListener('click', () => {
    draftDelegationMode = 'threshold';
    syncDelegationModeUI();
  });
  el<HTMLButtonElement>('dailyQuotaModeBtn').addEventListener('click', () => {
    const val = Math.max(0, Number(el<HTMLInputElement>('dailyQuotaInput').value) || 0);
    const cnyPer1M = currentState ? getActiveModelCnyPer1M(currentState) : 2.0;
    if (quotaMode === 'cost') {
      draftDailyCostLimit = val;
      draftDailyTokenLimit = val > 0 ? Math.max(1000, Math.round((val / cnyPer1M) * 1_000_000)) : 0;
      quotaMode = 'tokens';
    } else {
      draftDailyTokenLimit = Math.round(val);
      draftDailyCostLimit = val > 0 ? Math.max(0.01, Number(((val / 1_000_000) * cnyPer1M).toFixed(2))) : 0;
      quotaMode = 'cost';
    }
    syncQuotaInputUI();
  });
  el<HTMLButtonElement>('savePolicyBtn').addEventListener('click', () => void savePolicy());

  // Settings Modal listeners
  el<HTMLButtonElement>('settingsModalCloseBtn').addEventListener('click', closeSettingsModal);
  el<HTMLButtonElement>('settingsModalCancelBtn').addEventListener('click', closeSettingsModal);
  el<HTMLDivElement>('settingsModalBackdrop').addEventListener('click', (ev) => {
    if (ev.target === el<HTMLDivElement>('settingsModalBackdrop')) closeSettingsModal();
  });
  el<HTMLButtonElement>('settingsModalSaveBtn').addEventListener('click', () => void saveSettingsModal());
  el<HTMLButtonElement>('runEnvTestBtn').addEventListener('click', () => void runEnvTestInSettings(false));
  el<HTMLButtonElement>('runLiveTestBtn').addEventListener('click', () => void runEnvTestInSettings(true));
  el<HTMLButtonElement>('syncPricingBtn').addEventListener('click', () => void syncPricingInSettings());
  el<HTMLButtonElement>('openConfigBtn').addEventListener('click', () => void openConfigFileFromSettings());
  el<HTMLButtonElement>('openDebugLogBtn').addEventListener('click', () => void openDebugLogFromSettings());

  // API Modal listeners
  el<HTMLButtonElement>('apiModalCloseBtn').addEventListener('click', closeApiModal);
  el<HTMLButtonElement>('apiModalCancelBtn').addEventListener('click', closeApiModal);
  el<HTMLDivElement>('apiModalBackdrop').addEventListener('click', (ev) => {
    if (ev.target === el<HTMLDivElement>('apiModalBackdrop')) closeApiModal();
  });

  // Help Modal listeners
  el<HTMLButtonElement>('helpModalCloseBtn').addEventListener('click', closeHelpModal);
  el<HTMLDivElement>('helpModalBackdrop').addEventListener('click', (ev) => {
    if (ev.target === el<HTMLDivElement>('helpModalBackdrop')) closeHelpModal();
  });

  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      if (apiModalOpen) closeApiModal();
      if (helpModalOpen) closeHelpModal();
      if (settingsModalOpen) closeSettingsModal();
      if (policyModalOpen) closePolicyModal();
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (
      !document.hidden
      && currentState?.settings?.ui?.auto_refresh_enabled
      && !apiModalOpen
      && !helpModalOpen
      && !settingsModalOpen
      && !policyModalOpen
    ) {
      void refreshState();
    }
  });

  el<HTMLButtonElement>('modeTabPreset').addEventListener('click', () => {
    if (!modalEditId) {
      modalMode = 'preset';
      syncModalModeUI();
      prefillPriceInputs(
        el<HTMLInputElement>('presetModelInput').value,
        el<HTMLSelectElement>('presetVendorSelect').value === 'ollama',
      );
    }
  });
  el<HTMLButtonElement>('modeTabCustom').addEventListener('click', () => {
    if (!modalEditId) {
      modalMode = 'custom';
      syncModalModeUI();
      prefillPriceInputs(
        el<HTMLInputElement>('customModelInput').value,
        el<HTMLInputElement>('customBaseUrlInput').value.includes(':11434'),
      );
    }
  });
  el<HTMLSelectElement>('presetVendorSelect').addEventListener('change', () => syncPresetVendorSelection(true));
  el<HTMLSelectElement>('customAdapterSelect').addEventListener('change', syncCustomProtocolFields);
  for (const priceInputId of ['priceInputPer1M', 'priceCachePer1M', 'priceOutputPer1M']) {
    el<HTMLInputElement>(priceInputId).addEventListener('input', () => {
      priceInputsDirty = true;
    });
  }
  el<HTMLInputElement>('presetModelInput').addEventListener('input', () => {
    if (!priceInputsDirty) {
      prefillPriceInputs(
        el<HTMLInputElement>('presetModelInput').value,
        el<HTMLSelectElement>('presetVendorSelect').value === 'ollama',
      );
    }
  });
  el<HTMLInputElement>('customModelInput').addEventListener('input', () => {
    if (!priceInputsDirty) {
      prefillPriceInputs(
        el<HTMLInputElement>('customModelInput').value,
        el<HTMLInputElement>('customBaseUrlInput').value.includes(':11434'),
      );
    }
  });
  el<HTMLButtonElement>('apiModalSaveBtn').addEventListener('click', () => void saveModalApi());
  el<HTMLButtonElement>('apiModalDeleteBtn').addEventListener('click', () => void removeProviderFromModal());
}

app.ontoolresult = (result) => {
  if (result.structuredContent) {
    receivedInitialResult = true;
    renderAll(result.structuredContent as unknown as DashboardState);
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function bootstrap(): Promise<void> {
  setupListeners();
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  window.setTimeout(() => {
    if (!receivedInitialResult) void refreshState();
  }, 150);
}

void bootstrap();
