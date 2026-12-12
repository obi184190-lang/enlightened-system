import type { Metadata } from 'next';
import Link from 'next/link';
import SubscribeCard from '@/components/SubscribeCard';
import { getAllPosts } from '@/lib/blog';

export const metadata: Metadata = {
  title: '台股量化盤後復盤',
  description: '每個交易日 16:00 後更新：AI 量化模型的台股個股訊號、技術面動能與外資籌碼解讀。',
  alternates: { canonical: '/blog' },
};

export default function BlogIndex() {
  const posts = getAllPosts();
  return (
    <main className="mx-auto max-w-4xl px-6 py-16">
      <h1 className="text-4xl font-bold text-white">台股量化盤後復盤</h1>
      <p className="mt-3 text-slate-400">每個交易日收盤後由量化引擎自動整理。</p>

      {posts.length === 0 ? (
        <p className="mt-12 rounded-xl border border-white/10 p-8 text-center text-slate-400">第一篇復盤文章將於下個交易日 16:15 後發布。</p>
      ) : (
        <ul className="mt-10 divide-y divide-white/5">
          {posts.map((p) => (
            <li key={p.slug} className="py-6">
              <Link href={`/blog/${p.slug}`} className="group block">
                <time dateTime={p.date} className="text-sm text-slate-500">{p.date}</time>
                <h2 className="mt-1 text-xl font-semibold text-white group-hover:text-emerald-300">{p.title}</h2>
                {p.description && <p className="mt-2 text-slate-400">{p.description}</p>}
              </Link>
            </li>
          ))}
        </ul>
      )}

      <div className="mt-16">
        <SubscribeCard compact />
      </div>
    </main>
  );
}
