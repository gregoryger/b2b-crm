import axios from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { refreshAccess, tokens } from './client';

function axios401() {
  return Object.assign(new Error('401'), { isAxiosError: true, response: { status: 401 } });
}

describe('tokens', () => {
  beforeEach(() => localStorage.clear());

  it('refresh-токен не хранится в localStorage: только access и признак сессии', () => {
    tokens.setAccess('a1');
    expect(tokens.access).toBe('a1');
    expect(tokens.hasSession).toBe(true);
    expect(Object.keys(localStorage).sort()).toEqual(['crm.access', 'crm.session']);
    tokens.clear();
    expect(tokens.hasSession).toBe(false);
  });

  it('старый refresh-токен из localStorage считается сессией и удаляется при выходе', () => {
    localStorage.setItem('crm.refresh', 'legacy');
    expect(tokens.hasSession).toBe(true);
    tokens.clear();
    expect(localStorage.getItem('crm.refresh')).toBeNull();
  });
});

describe('refreshAccess', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it('обновляет токен через cookie (без тела запроса) и сохраняет новый access', async () => {
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { access_token: 'new' } });
    tokens.setAccess('old');
    await expect(refreshAccess('old')).resolves.toBe('new');
    expect(post).toHaveBeenCalledWith('/api/v1/auth/refresh', undefined);
    expect(tokens.access).toBe('new');
  });

  it('если другая вкладка уже обновила токен — берёт его, не тратя одноразовый refresh-токен', async () => {
    const post = vi.spyOn(axios, 'post');
    tokens.setAccess('fresh-from-other-tab');
    await expect(refreshAccess('stale')).resolves.toBe('fresh-from-other-tab');
    expect(post).not.toHaveBeenCalled();
  });

  it('одновременные 401 в одной вкладке дают один запрос обновления', async () => {
    let resolve!: (v: unknown) => void;
    const post = vi.spyOn(axios, 'post').mockReturnValue(new Promise((r) => { resolve = r; }));
    const calls = [refreshAccess(null), refreshAccess(null), refreshAccess(null)];
    resolve({ data: { access_token: 't' } });
    await expect(Promise.all(calls)).resolves.toEqual(['t', 't', 't']);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('старый refresh-токен отправляется один раз в теле и удаляется', async () => {
    localStorage.setItem('crm.refresh', 'legacy');
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { access_token: 'migrated' } });
    await refreshAccess(null);
    expect(post).toHaveBeenCalledWith('/api/v1/auth/refresh', { refresh_token: 'legacy' });
    expect(localStorage.getItem('crm.refresh')).toBeNull();
  });

  it('401 завершает сессию, а сетевая ошибка — нет', async () => {
    tokens.setAccess('x');
    vi.spyOn(axios, 'post').mockRejectedValueOnce(new Error('Network Error'));
    await expect(refreshAccess('x')).resolves.toBeNull();
    expect(tokens.hasSession).toBe(true);
    vi.spyOn(axios, 'post').mockRejectedValueOnce(axios401());
    await expect(refreshAccess('x')).resolves.toBeNull();
    expect(tokens.hasSession).toBe(false);
  });

  it('вкладки обновляют токен по очереди через Web Locks', async () => {
    const request = vi.fn((_name: string, cb: () => Promise<unknown>) => cb());
    vi.stubGlobal('navigator', { ...navigator, locks: { request } });
    vi.spyOn(axios, 'post').mockResolvedValue({ data: { access_token: 'locked' } });
    await expect(refreshAccess(null)).resolves.toBe('locked');
    expect(request).toHaveBeenCalledWith('crm-auth-refresh', expect.any(Function));
  });
});
