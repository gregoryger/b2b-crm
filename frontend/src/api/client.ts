import axios, { AxiosError, AxiosRequestConfig } from 'axios';
import { notifications } from '@mantine/notifications';

const ACCESS = 'crm.access';
// Признак «пользователь входил в этом браузере»: сам refresh-токен лежит в HttpOnly-cookie и JavaScript не виден
const SESSION = 'crm.session';
// Старые версии интерфейса хранили refresh-токен в localStorage — однократно переносим его в cookie
const LEGACY_REFRESH = 'crm.refresh';

export const tokens = {
  get access() {
    return localStorage.getItem(ACCESS);
  },
  get hasSession() {
    return !!(localStorage.getItem(SESSION) || localStorage.getItem(ACCESS) || localStorage.getItem(LEGACY_REFRESH));
  },
  setAccess(access: string) {
    localStorage.setItem(ACCESS, access);
    localStorage.setItem(SESSION, '1');
  },
  clear() {
    localStorage.removeItem(ACCESS);
    localStorage.removeItem(SESSION);
    localStorage.removeItem(LEGACY_REFRESH);
  },
};

export const api = axios.create({ baseURL: '/api/v1' });

api.interceptors.request.use((config) => {
  const t = tokens.access;
  if (t) config.headers.Authorization = `Bearer ${t}`;
  return config;
});

async function doRefresh(staleAccess: string | null): Promise<string | null> {
  // Пока ждали блокировку, другая вкладка могла уже обновить токен — берём его, не тратя refresh-токен
  const current = tokens.access;
  if (current && current !== staleAccess) return current;
  const legacy = localStorage.getItem(LEGACY_REFRESH);
  try {
    const { data } = await axios.post('/api/v1/auth/refresh', legacy ? { refresh_token: legacy } : undefined);
    localStorage.removeItem(LEGACY_REFRESH);
    tokens.setAccess(data.access_token);
    return data.access_token;
  } catch (e) {
    if ((e as AxiosError).response?.status === 401) tokens.clear();
    return null;
  }
}

let refreshing: Promise<string | null> | null = null;

/**
 * Обновление access-токена. Refresh-токен одноразовый (ротация), поэтому вкладки обновляют его строго
 * по очереди (Web Locks API): иначе две вкладки предъявили бы один токен, и сервер принял бы это за кражу.
 */
export function refreshAccess(staleAccess: string | null = tokens.access): Promise<string | null> {
  if (!refreshing) {
    const run = () => doRefresh(staleAccess);
    const locked = typeof navigator !== 'undefined' && navigator.locks
      ? navigator.locks.request('crm-auth-refresh', run)
      : run();
    refreshing = locked.finally(() => (refreshing = null));
  }
  return refreshing;
}

const NO_RETRY = ['/auth/login', '/auth/2fa', '/auth/refresh', '/auth/logout'];

api.interceptors.response.use(
  (r) => r,
  async (error: AxiosError) => {
    const original = error.config as AxiosRequestConfig & { _retry?: boolean };
    if (error.response?.status === 401 && original && !original._retry
        && !NO_RETRY.some((u) => original.url?.includes(u))) {
      original._retry = true;
      const sent = String(original.headers?.Authorization ?? '').replace(/^Bearer /, '') || null;
      const newToken = await refreshAccess(sent);
      if (newToken) {
        original.headers = { ...(original.headers || {}), Authorization: `Bearer ${newToken}` };
        return api(original);
      }
      window.dispatchEvent(new Event('crm:logout'));
    }
    if (error.response?.status === 429) {
      notifications.show({ color: 'orange', title: 'Слишком много запросов', message: 'Подождите минуту' });
    }
    return Promise.reject(error);
  },
);

export function errorMessage(e: unknown): string {
  const err = e as AxiosError<{ detail?: string | { msg: string }[] }>;
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg).join('; ');
  if (err?.response?.status === 403) return 'Недостаточно прав';
  if (err?.response?.status && err.response.status >= 500) return 'Ошибка сервера. Повторите попытку позже';
  if (err?.message === 'Network Error') return 'Нет связи с сервером';
  return 'Что-то пошло не так';
}

export function notifyError(e: unknown, title = 'Ошибка') {
  notifications.show({ color: 'red', title, message: errorMessage(e) });
}

export function notifyOk(message: string, title?: string) {
  notifications.show({ color: 'teal', title, message });
}

/** Скачивание файла (PDF, Excel) с авторизацией */
export async function download(url: string, params?: Record<string, unknown>, fallbackName = 'file') {
  try {
    const res = await api.get(url, { params, responseType: 'blob', paramsSerializer: { indexes: null } });
    const disp = (res.headers['content-disposition'] as string) || '';
    const m = /filename\*=UTF-8''([^;]+)/.exec(disp) || /filename="?([^";]+)"?/.exec(disp);
    const name = m ? decodeURIComponent(m[1]) : fallbackName;
    const href = URL.createObjectURL(res.data);
    const a = document.createElement('a');
    a.href = href;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 5000);
  } catch (e) {
    notifyError(e, 'Не удалось скачать файл');
  }
}

/** Открыть PDF в новой вкладке (с авторизацией) */
export async function openPdf(url: string) {
  const win = window.open('', '_blank');
  try {
    const res = await api.get(url, { responseType: 'blob' });
    const href = URL.createObjectURL(res.data);
    if (win) win.location.href = href;
    else window.location.href = href;
  } catch (e) {
    win?.close();
    notifyError(e, 'Не удалось сформировать PDF');
  }
}
