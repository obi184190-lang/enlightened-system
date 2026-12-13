import type { MetadataRoute } from 'next';
import { SITE_DESCRIPTION, SITE_NAME } from '@/lib/site';

// Web App Manifest：Chrome / Edge「建立捷徑」與安裝到 Windows 桌面時使用的高解析圖示
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: SITE_NAME,
    short_name: SITE_NAME,
    description: SITE_DESCRIPTION,
    start_url: '/',
    display: 'standalone',
    background_color: '#0B0F19',
    theme_color: '#0B0F19',
    icons: [
      { src: '/icon.svg', sizes: 'any', type: 'image/svg+xml' },
      { src: '/icon1/192', sizes: '192x192', type: 'image/png' },
      { src: '/icon1/512', sizes: '512x512', type: 'image/png' },
    ],
  };
}
