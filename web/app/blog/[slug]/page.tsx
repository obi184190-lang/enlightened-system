import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import SubscribeCard from '@/components/SubscribeCard';
import { getAllSlugs, getPost } from '@/lib/blog';
import { SITE_NAME, SITE_URL, jsonLd } from '@/lib/site';

type Props = { params: Promise<{ slug: string }> };

export const dynamicParams = false;

export function generateStaticParams() {
  return getAllSlugs().map((slug) => ({ slug }));
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const post = getPost((await params).slug);
  if (!post) return {};
  return {
    title: post.title,
    description: post.description,
    keywords: post.keywords,
    alternates: { canonical: `/blog/${post.slug}` },
    openGraph: { type: 'article', title: post.title, description: post.description, publishedTime: post.date },
  };
}

export default async function BlogPost({ params }: Props) {
  const post = getPost((await params).slug);
  if (!post) notFound();

  const url = `${SITE_URL}/blog/${post.slug}`;
  const articleLd = {
    '@context': 'https://schema.org',
    '@type': 'Article',
    headline: post.title,
    description: post.description,
    datePublished: post.date,
    dateModified: post.date,
    inLanguage: 'zh-Hant-TW',
    keywords: post.keywords.join(', '),
    mainEntityOfPage: { '@type': 'WebPage', '@id': url },
    author: { '@type': 'Organization', name: post.author },
    publisher: { '@type': 'Organization', name: SITE_NAME, url: SITE_URL },
  };
  const faqLd =
    post.faqs.length > 0
      ? {
          '@context': 'https://schema.org',
          '@type': 'FAQPage',
          mainEntity: post.faqs.map((f) => ({
            '@type': 'Question',
            name: f.question,
            acceptedAnswer: { '@type': 'Answer', text: f.answer },
          })),
        }
      : null;

  return (
    <main className="mx-auto max-w-3xl px-6 py-16">
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(articleLd) }} />
      {faqLd && <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(faqLd) }} />}

      <Link href="/blog" className="text-sm text-emerald-400 hover:text-emerald-300">← 所有復盤</Link>
      <header className="mt-6">
        <time dateTime={post.date} className="text-sm text-slate-500">{post.date}</time>
        <h1 className="mt-2 text-3xl font-bold leading-tight text-white sm:text-4xl">{post.title}</h1>
        {post.description && <p className="mt-4 text-lg text-slate-400">{post.description}</p>}
      </header>

      <article
        className="prose prose-invert prose-slate prose-a:text-emerald-400 mt-10 max-w-none prose-headings:scroll-mt-20 prose-table:text-sm"
        dangerouslySetInnerHTML={{ __html: post.html }}
      />

      {/* 付費牆轉換 CTA */}
      <section className="mt-16">
        <div className="mb-6 rounded-xl border border-amber-400/30 bg-amber-400/5 p-6">
          <h2 className="text-xl font-bold text-amber-200">🔒 今日 BUY 訊號的完整點位已上鎖</h2>
          <p className="mt-2 text-slate-300">
            進場價、量化信心度、+15% 目標價與 -5% 停損價只提供給會員。現在開始試用，今晚就能看到完整數據。
          </p>
        </div>
        <SubscribeCard />
      </section>
    </main>
  );
}
