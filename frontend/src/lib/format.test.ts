import { describe, expect, it } from 'vitest';
import { date, fileSize, initials, money, moneyShort, num, plural } from './format';

// toLocaleString('ru-RU') разделяет разряды неразрывным пробелом — для сравнения приводим к обычному
const norm = (s: string) => s.replace(/\s/g, ' ');

describe('format', () => {
  it('money', () => {
    expect(norm(money(1234567))).toBe('1 234 567 ₽');
    expect(norm(money(1234.5, 'USD', 2))).toBe('1 234,50 $');
    expect(norm(money(null))).toBe('0 ₽');
    expect(norm(money('42', 'XYZ'))).toBe('42 XYZ');
  });

  it('moneyShort', () => {
    expect(norm(moneyShort(1_250_000))).toBe('1,3 млн ₽');
    expect(norm(moneyShort(2_000_000_000, 'EUR'))).toBe('2 млрд €');
    expect(norm(moneyShort(15_400))).toBe('15 тыс. ₽');
    expect(norm(moneyShort(999))).toBe('999 ₽');
    expect(norm(moneyShort(-3_000_000))).toBe('-3 млн ₽');
  });

  it('num, date, fileSize, initials', () => {
    expect(norm(num(1234.567, 2))).toBe('1 234,57');
    expect(date('2026-03-05T10:00:00')).toBe('05.03.2026');
    expect(date(null)).toBe('—');
    expect(fileSize(512)).toBe('512 Б');
    expect(fileSize(2048)).toBe('2 КБ');
    expect(fileSize(5 * 1024 * 1024)).toBe('5.0 МБ');
    expect(initials('Петров Иван')).toBe('ПИ');
    expect(initials('')).toBe('?');
  });

  it('plural', () => {
    const f: [string, string, string] = ['сделка', 'сделки', 'сделок'];
    expect([1, 2, 5, 11, 21, 22, 111].map((n) => plural(n, f))).toEqual(
      ['сделка', 'сделки', 'сделок', 'сделок', 'сделка', 'сделки', 'сделок']);
  });
});
