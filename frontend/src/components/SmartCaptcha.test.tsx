import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MantineProvider } from '@mantine/core';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
// jsdom не реализует matchMedia, а MantineProvider его использует
window.matchMedia ??= ((query: string) => ({
  matches: false, media: query, onchange: null, addListener: () => {}, removeListener: () => {},
  addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

// Модуль хранит промис загрузки скрипта — каждому тесту свежая копия
const freshModule = async () => {
  vi.resetModules();
  return import('./SmartCaptcha');
};

function fakeApi() {
  let callback: ((t: string) => void) | undefined;
  let expired: (() => void) | undefined;
  const api = {
    render: vi.fn((_el: HTMLElement, p: { sitekey: string; callback?: (t: string) => void }) => {
      callback = p.callback;
      return 7;
    }),
    destroy: vi.fn(),
    subscribe: vi.fn((_id: number, _e: string, fn: () => void) => {
      expired = fn;
      return unsubscribe;
    }),
  };
  const unsubscribe = vi.fn();
  return { api, unsubscribe, solve: (t: string) => callback?.(t), expire: () => expired?.() };
}

beforeEach(() => {
  delete window.smartCaptcha;
  document.head.querySelectorAll('script').forEach((s) => s.remove());
});

afterEach(() => {
  delete window.smartCaptcha;
});

describe('loadSmartCaptcha', () => {
  it('подключает скрипт один раз и ждёт готовности API', async () => {
    const { CAPTCHA_SCRIPT, loadSmartCaptcha } = await freshModule();
    const p1 = loadSmartCaptcha();
    const p2 = loadSmartCaptcha();
    const scripts = document.head.querySelectorAll('script');
    expect(scripts).toHaveLength(1);
    expect(scripts[0].src).toBe(CAPTCHA_SCRIPT);
    const { api } = fakeApi();
    window.smartCaptcha = api;
    window.__crmSmartCaptchaReady?.();
    await expect(p1).resolves.toBe(api);
    await expect(p2).resolves.toBe(api);
  });

  it('после ошибки загрузки пробует снова', async () => {
    const { loadSmartCaptcha } = await freshModule();
    const first = loadSmartCaptcha();
    document.head.querySelector('script')?.dispatchEvent(new Event('error'));
    await expect(first).rejects.toThrow();
    expect(document.head.querySelectorAll('script')).toHaveLength(0);
    loadSmartCaptcha();
    expect(document.head.querySelectorAll('script')).toHaveLength(1);
  });
});

describe('SmartCaptcha', () => {
  it('отрисовывает виджет, передаёт токен и убирает виджет при размонтировании', async () => {
    const { default: SmartCaptcha } = await freshModule();
    const fake = fakeApi();
    window.smartCaptcha = fake.api;
    const onToken = vi.fn();
    const el = document.createElement('div');
    const root = createRoot(el);
    await act(async () => {
      root.render(
        <MantineProvider>
          <SmartCaptcha siteKey="site-key" onToken={onToken} />
        </MantineProvider>,
      );
    });
    expect(fake.api.render).toHaveBeenCalledWith(
      expect.any(HTMLElement),
      expect.objectContaining({ sitekey: 'site-key', hl: 'ru' }),
    );
    fake.solve('token-1');
    expect(onToken).toHaveBeenLastCalledWith('token-1');
    fake.expire();
    expect(onToken).toHaveBeenLastCalledWith(null);
    await act(async () => root.unmount());
    expect(fake.unsubscribe).toHaveBeenCalled();
    expect(fake.api.destroy).toHaveBeenCalledWith(7);
  });
});
