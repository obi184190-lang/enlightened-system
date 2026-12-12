import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  // 部落格文章在 build 時從 generated_marketing/ 讀取；Vercel 請把 Root Directory 設為 web
  poweredByHeader: false,
};

export default nextConfig;
