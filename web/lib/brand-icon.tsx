// 金色量化圖表品牌圖示：供 app/icon1.tsx 與 app/apple-icon.tsx 以 ImageResponse 產生 PNG。
// 圖形與 app/icon.svg 一致（64x64 座標系，等比縮放）。
export function BrandIcon({ size, rounded = true }: { size: number; rounded?: boolean }) {
  return (
    <div
      style={{
        width: size,
        height: size,
        display: 'flex',
        background: '#0B0F19',
        borderRadius: rounded ? size * (14 / 64) : 0,
      }}
    >
      <svg width={size} height={size} viewBox="0 0 64 64">
        <defs>
          <linearGradient id="g" x1="0" y1="1" x2="1" y2="0">
            <stop offset="0" stopColor="#F59E0B" />
            <stop offset="1" stopColor="#FBBF24" />
          </linearGradient>
        </defs>
        <g fill="url(#g)">
          <rect x="12.5" y="40" width="3" height="14" rx="1.5" />
          <rect x="10" y="43" width="8" height="8" rx="1.5" />
          <rect x="28.5" y="28" width="3" height="22" rx="1.5" />
          <rect x="26" y="32" width="8" height="14" rx="1.5" />
          <rect x="44.5" y="14" width="3" height="32" rx="1.5" />
          <rect x="42" y="19" width="8" height="21" rx="1.5" />
        </g>
        <path d="M8 36 L22 30 L34 22 L54 9" fill="none" stroke="#FBBF24" strokeWidth="4.5" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M45 8 L55 8.5 L52 18" fill="none" stroke="#FBBF24" strokeWidth="4.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </div>
  );
}
