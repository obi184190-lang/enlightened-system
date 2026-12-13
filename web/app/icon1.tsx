import { ImageResponse } from 'next/og';
import { BrandIcon } from '@/lib/brand-icon';

// 高解析 PNG favicon（192 / 512），供 Windows 桌面捷徑、Android 與不支援 SVG favicon 的瀏覽器使用
export const contentType = 'image/png';

export function generateImageMetadata() {
  return [
    { id: '192', size: { width: 192, height: 192 }, contentType },
    { id: '512', size: { width: 512, height: 512 }, contentType },
  ];
}

export default async function Icon({ id }: { id: Promise<string> }) {
  const size = Number(await id);
  return new ImageResponse(<BrandIcon size={size} />, { width: size, height: size });
}
