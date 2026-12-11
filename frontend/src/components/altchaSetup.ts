// Виджет ALTCHA подключается отдельным чанком, только когда при входе нужна проверка.
// Сборка «external»: Web Worker — отдельный файл с того же домена, без blob: и inline-скриптов,
// поэтому строгая CSP интерфейса (script-src 'self') не ослабляется.
import 'altcha/external';
import 'altcha/altcha.css';
import 'altcha/i18n/ru';
import Pbkdf2Worker from 'altcha/workers/pbkdf2?worker';

globalThis.$altcha.algorithms.set('PBKDF2/SHA-256', () => new Pbkdf2Worker());
