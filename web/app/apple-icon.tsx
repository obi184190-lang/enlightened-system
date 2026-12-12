import { ImageResponse } from 'next/og';
import { BrandIcon } from '@/lib/brand-icon';

// iOS 主畫面 / 桌面捷徑圖示（180x180）；iOS 會自行套用圓角，所以底色鋪滿
export const size = { width: 180, height: 180 };
export const contentType = 'image/png';

export default function AppleIcon() {
  return new ImageResponse(<BrandIcon size={180} rounded={false} />, size);
}
