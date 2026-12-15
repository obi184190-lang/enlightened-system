import type { Metadata } from 'next';
import Link from 'next/link';
import { Analytics } from '@vercel/analytics/next';
import { CAPAFY_URL, SITE_DESCRIPTION, SITE_NAME, SITE_URL } from '@/lib/site';
import Disclaimer from '@/components/Disclaimer';
import './globals.css';

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: `${SITE_NAME}｜台股 AI 量化日報與盤後訊號`, template: `%s｜${SITE_NAME}` },
  description: SITE_DESCRIPTION,
  alternates: { canonical: '/' },
  openGraph: { type: 'website', locale: 'zh_TW', siteName: SITE_NAME, url: SITE_URL },
  // Google Search Console 網域驗證（輸出 <meta name="google-site-verification" ...>）
  verification: { google: 'yRZvWkl8NLZE76zYEsnrBwy5oD4JlQjKXmDOMyyAWEs' },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-Hant-TW">
      <body className="min-h-screen bg-slate-950 font-sans text-slate-200 antialiased">
        <header className="sticky top-0 z-20 border-b border-white/5 bg-slate-950/80 backdrop-blur">
          <nav className="mx-auto flex max-w-6xl items-center justify-between px-6 py-4">
            <Link href="/" className="flex items-center gap-2 font-bold text-white">
              <span className="grid h-8 w-8 place-items-center rounded-lg bg-emerald-500 text-slate-950">開</span>
              <span className="hidden sm:inline">{SITE_NAME}</span>
            </Link>
            <div className="flex items-center gap-6 text-sm">
              <Link href="/#engines" className="text-slate-400 hover:text-white">雙引擎</Link>
              <Link href="/#sandbox" className="text-slate-400 hover:text-white">AI 診股</Link>
              <Link href="/blog" className="text-slate-400 hover:text-white">盤後復盤</Link>
              <a href={CAPAFY_URL} target="_blank" rel="noopener" className="rounded-lg bg-emerald-500 px-4 py-2 font-semibold text-slate-950 hover:bg-emerald-400">
                免費試用
              </a>
            </div>
          </nav>
        </header>
        {children}
        <footer className="border-t border-white/5">
          <div className="mx-auto max-w-6xl space-y-4 px-6 py-10">
            <Disclaimer />
            <p className="text-xs text-slate-600">© {new Date().getFullYear()} {SITE_NAME}</p>
          </div>
        </footer>
        <Analytics />
      </body>
    </html>
  );
}
