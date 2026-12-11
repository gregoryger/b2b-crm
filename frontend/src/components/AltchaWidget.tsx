import { useEffect, useRef, useState } from 'react';
import { Alert, Loader } from '@mantine/core';
import type {} from 'altcha/types/react';

/** Проверка «Я не робот» (ALTCHA): браузер решает задачу proof-of-work, внешних сервисов нет.
 *  Задачу присылает сервер (поле captcha_challenge), решение уходит вместе с паролем. */

export type AltchaChallenge = Record<string, unknown>;

let setup: Promise<unknown> | null = null;
export function loadAltcha(): Promise<unknown> {
  setup ??= import('./altchaSetup').catch((e) => {
    setup = null;
    throw e;
  });
  return setup;
}

interface Props {
  challenge: AltchaChallenge;
  /** Решение задачи; null — решения пока нет или оно устарело */
  onSolved: (payload: string | null) => void;
}

export default function AltchaWidget({ challenge, onSolved }: Props) {
  const widget = useRef<HTMLElement>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const secure = typeof window === 'undefined' || window.isSecureContext;

  useEffect(() => {
    if (!secure) return;
    let cancelled = false;
    loadAltcha()
      .then(() => !cancelled && setReady(true))
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
    };
  }, [secure]);

  useEffect(() => {
    const el = widget.current;
    if (!ready || !el) return;
    const onState = (e: Event) => {
      const { state, payload } = (e as CustomEvent<{ state: string; payload?: string }>).detail;
      onSolved(state === 'verified' && payload ? payload : null);
    };
    el.addEventListener('statechange', onState);
    return () => el.removeEventListener('statechange', onState);
  }, [ready, onSolved]);

  if (!secure) {
    return (
      <Alert color="orange">
        Проверка «Я не робот» работает только по защищённому соединению (HTTPS). Повторите вход через 15 минут
        или обратитесь к администратору.
      </Alert>
    );
  }
  if (failed) {
    return <Alert color="orange">Не удалось загрузить проверку «Я не робот». Обновите страницу.</Alert>;
  }
  if (!ready) return <Loader size="sm" />;
  return (
    <altcha-widget
      ref={widget}
      challenge={JSON.stringify(challenge)}
      auto="onload"
      language="ru"
      name="captcha"
    />
  );
}
