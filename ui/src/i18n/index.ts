import zhCN from './zh-CN.json';
import zhTW from './zh-TW.json';
import enUS from './en-US.json';

export type LanguageCode = 'zh-CN' | 'zh-TW' | 'en-US';
export type TranslationDict = typeof zhCN;

export const LOCALES: Record<LanguageCode, TranslationDict> = {
  'zh-CN': zhCN,
  'zh-TW': zhTW,
  'en-US': enUS,
};

export function normalizeLanguage(lang?: string): LanguageCode {
  if (lang === 'zh-TW' || lang === 'en-US' || lang === 'zh-CN') return lang;
  return 'zh-CN';
}

export function t(
  lang: string,
  key: keyof TranslationDict,
  vars?: Record<string, string | number>,
): string {
  const dict = LOCALES[normalizeLanguage(lang)];
  const raw = dict[key];
  let str = Array.isArray(raw) ? raw.join(',') : String(raw ?? key);
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v));
    }
  }
  return str;
}

export function tDynamic(lang: string, key: string, fallback: string): string {
  const dict = LOCALES[normalizeLanguage(lang)] as Record<string, unknown>;
  const val = dict[key];
  if (typeof val === 'string' && val.length > 0) return val;
  return fallback;
}
