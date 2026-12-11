import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MantineProvider } from '@mantine/core';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Сам виджет (Web Component + Web Worker) в jsdom не запускается: проверяем связку с React
vi.mock('./altchaSetup', () => ({}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
window.matchMedia ??= ((query: string) => ({
  matches: false, media: query, onchange: null, addListener: () => {}, removeListener: () => {},
  addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

const challenge = { parameters: { algorithm: 'PBKDF2/SHA-256', nonce: 'n', salt: 's' }, signature: 'sig' };

let el: HTMLDivElement;
let root: Root;

async function render(onSolved: (p: string | null) => void) {
  const { default: AltchaWidget } = await import('./AltchaWidget');
  await act(async () => {
    root.render(
      <MantineProvider>
        <AltchaWidget challenge={challenge} onSolved={onSolved} />
      </MantineProvider>,
    );
  });
}

beforeEach(() => {
  el = document.createElement('div');
  document.body.appendChild(el);
  root = createRoot(el);
});

afterEach(async () => {
  await act(async () => root.unmount());
  el.remove();
  vi.unstubAllGlobals();
});

describe('AltchaWidget', () => {
  it('передаёт задачу виджету и отдаёт решение после проверки', async () => {
    vi.stubGlobal('isSecureContext', true);
    const onSolved = vi.fn();
    await render(onSolved);
    const widget = el.querySelector('altcha-widget');
    expect(widget).not.toBeNull();
    expect(JSON.parse(widget!.getAttribute('challenge')!)).toEqual(challenge);
    expect(widget!.getAttribute('auto')).toBe('onload');

    const fire = (detail: object) => widget!.dispatchEvent(new CustomEvent('statechange', { detail }));
    fire({ state: 'verifying' });
    expect(onSolved).toHaveBeenLastCalledWith(null);
    fire({ state: 'verified', payload: 'solution-b64' });
    expect(onSolved).toHaveBeenLastCalledWith('solution-b64');
    fire({ state: 'expired' });
    expect(onSolved).toHaveBeenLastCalledWith(null);
  });

  it('без HTTPS объясняет, почему проверка недоступна', async () => {
    vi.stubGlobal('isSecureContext', false);
    await render(vi.fn());
    expect(el.querySelector('altcha-widget')).toBeNull();
    expect(el.textContent).toContain('HTTPS');
  });
});
