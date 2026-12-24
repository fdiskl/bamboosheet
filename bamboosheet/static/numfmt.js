// The text of a number in a display format ({kind, decimals?, thousands?, symbol?}); no imports, so the grid can use it.

const group = (s) => s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
const fixed = (x, d, thousands) => {
  const s = Math.abs(x).toFixed(d);
  const [i, f] = s.split('.');
  return (thousands ? group(i) : i) + (f ? '.' + f : '');
};

// Null when there is no format or the value is not a finite number.
export function formatValue(v, f) {
  if (!f || typeof v !== 'number' || !Number.isFinite(v)) return null;
  const d = Number.isInteger(f.decimals) ? Math.min(15, Math.max(0, f.decimals)) : null;
  const neg = v < 0 ? '-' : '';
  switch (f.kind) {
    case 'number': {
      if (d != null) return neg + fixed(v, d, !!f.thousands);
      const plain = String(Number(Math.abs(v).toPrecision(10)));
      return /e/i.test(plain) ? neg + plain : neg + (f.thousands ? group(plain.split('.')[0]) + (plain.includes('.') ? '.' + plain.split('.')[1] : '') : plain);
    }
    case 'percent': return neg + fixed(Math.abs(v) * 100, d ?? 1, !!f.thousands) + '%';
    case 'currency': return neg + (f.symbol ?? '$') + fixed(v, d ?? 2, f.thousands !== false);
    case 'scientific': return v.toExponential(d ?? 2).replace(/e([+-])(\d)$/, 'e$10$2');
    default: return null;
  }
}

