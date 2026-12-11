import { useEffect, useRef, useState } from 'react';
import { Alert } from '@mantine/core';

/** Виджет Yandex SmartCaptcha (https://yandex.cloud/ru/docs/smartcaptcha/concepts/widget-methods).
 *  Скрипт загружается только когда капча действительно нужна — после нескольких неудачных попыток входа. */

const READY_CALLBACK = '__crmSmartCaptchaReady';
export const CAPTCHA_SCRIPT = `https://smartcaptcha.cloud.yandex.ru/captcha.js?render=onload&onload=${READY_CALLBACK}`;

interface SmartCaptchaApi {
  render: (
    container: HTMLElement,
    params: { sitekey: string; hl?: 'ru'; callback?: (token: string) => void },
  ) => number;
  destroy: (widgetId?: number) => void;
  subscribe: (widgetId: number, event: 'token-expired', fn: () => void) => () => void;
}

declare global {
  interface Window {
    smartCaptcha?: SmartCaptchaApi;
    [READY_CALLBACK]?: () => void;
  }
}

let loading: Promise<SmartCaptchaApi> | null = null;

export function loadSmartCaptcha(): Promise<SmartCaptchaApi> {
  if (window.smartCaptcha) return Promise.resolve(window.smartCaptcha);
  if (!loading) {
    loading = new Promise<SmartCaptchaApi>((resolve, reject) => {
      const script = document.createElement('script');
      const fail = () => {
        loading = null; // следующая попытка загрузит скрипт заново
        script.remove();
        reject(new Error('SmartCaptcha не загрузилась'));
      };
      window[READY_CALLBACK] = () => (window.smartCaptcha ? resolve(window.smartCaptcha) : fail());
      script.src = CAPTCHA_SCRIPT;
      script.async = true;
      script.onerror = fail;
      document.head.appendChild(script);
    });
  }
  return loading;
}

interface Props {
  siteKey: string;
  /** Токен после прохождения проверки; null — токен истёк, нужно пройти заново */
  onToken: (token: string | null) => void;
}

export default function SmartCaptcha({ siteKey, onToken }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let cleanup: (() => void) | undefined;
    loadSmartCaptcha()
      .then((api) => {
        if (cancelled || !container.current) return;
        const id = api.render(container.current, { sitekey: siteKey, hl: 'ru', callback: (t) => onToken(t) });
        const unsubscribe = api.subscribe(id, 'token-expired', () => onToken(null));
        cleanup = () => {
          unsubscribe();
          api.destroy(id);
        };
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      cleanup?.();
    };
  }, [siteKey, onToken]);

  return (
    <>
      {/* Высота задана заранее, чтобы форма не «прыгала» при появлении виджета */}
      <div ref={container} style={{ minHeight: 102 }} />
      {failed && (
        <Alert color="orange">
          Не удалось загрузить проверку «Я не робот». Проверьте подключение к интернету и обновите страницу.
        </Alert>
      )}
    </>
  );
}
