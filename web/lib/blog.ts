import fs from 'node:fs';
import path from 'node:path';
import matter from 'gray-matter';
import { Marked } from 'marked';

// 由 marketing_content_engine.py --mode evening 產出，GitHub Actions commit 回 main
export const BLOG_DIR = path.join(process.cwd(), 'generated_marketing', 'blog');

export type Faq = { question: string; answer: string };

export type PostMeta = {
  slug: string;
  title: string;
  description: string;
  date: string; // YYYY-MM-DD
  keywords: string[];
  author: string;
};

export type Post = PostMeta & {
  html: string;
  faqs: Faq[];
};

// 文章由 LLM 產生：不信任其中的原始 HTML，一律跳脫成文字
const marked = new Marked({
  gfm: true,
  renderer: {
    html({ text }) {
      return escapeHtml(text);
    },
  },
});

function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function toDateString(v: unknown, fallback: string): string {
  if (v instanceof Date && !Number.isNaN(v.getTime())) return v.toISOString().slice(0, 10);
  if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}/.test(v)) return v.slice(0, 10);
  return fallback;
}

function listSlugsFromDisk(): string[] {
  if (!fs.existsSync(BLOG_DIR)) return [];
  return fs
    .readdirSync(BLOG_DIR)
    .filter((f) => f.endsWith('.md'))
    .map((f) => f.replace(/\.md$/, ''));
}

/**
 * 從文末「## 常見問題 Q&A」擷取問答。
 * 支援 `### Q1：問題` / `### Q1: 問題` / `### 問題？` 等寫法；答案為下一個 ### 或 ## 之前的文字。
 */
export function extractFaqs(markdown: string): Faq[] {
  const section = markdown.match(/^##\s*(?:常見問題|FAQ|Q\s*&\s*A)[^\n]*\n([\s\S]*?)(?=^##\s(?!#)|^---\s*$|(?![\s\S]))/im);
  if (!section) return [];
  const faqs: Faq[] = [];
  const re = /^###\s*(?:Q\d+\s*[：:.、]\s*)?(.+)\n([\s\S]*?)(?=^###\s|(?![\s\S]))/gm;
  let m: RegExpExecArray | null;
  while ((m = re.exec(section[1])) !== null) {
    const question = m[1].trim();
    const answer = m[2]
      .replace(/^\s*(?:A\d*\s*[：:])\s*/i, '')
      .replace(/[*_`>#]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (question && answer) faqs.push({ question, answer });
  }
  return faqs;
}

function parse(slug: string): Post | null {
  if (!/^[\w-]+$/.test(slug)) return null; // 防止路徑穿越
  const file = path.join(BLOG_DIR, `${slug}.md`);
  if (!fs.existsSync(file)) return null;
  const { data, content } = matter(fs.readFileSync(file, 'utf8').replace(/\r\n?/g, '\n'));
  const dateFromName = slug.match(/^\d{4}-\d{2}-\d{2}/)?.[0] ?? '1970-01-01';
  return {
    slug,
    title: String(data.title ?? slug),
    description: String(data.description ?? ''),
    date: toDateString(data.date, dateFromName),
    keywords: Array.isArray(data.keywords) ? data.keywords.map(String) : [],
    author: String(data.author ?? '開明體系台股量化情報專家'),
    html: marked.parse(content, { async: false }) as string,
    faqs: extractFaqs(content),
  };
}

export function getAllPosts(): PostMeta[] {
  return listSlugsFromDisk()
    .map(parse)
    .filter((p): p is Post => p !== null)
    .map(({ html: _html, faqs: _faqs, ...meta }) => meta)
    .sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
}

export function getPost(slug: string): Post | null {
  return parse(slug);
}

export function getAllSlugs(): string[] {
  return listSlugsFromDisk();
}
