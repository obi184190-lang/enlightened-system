import { DISCLAIMER } from '@/lib/site';

export default function Disclaimer() {
  return (
    <p className="rounded-lg border border-white/5 bg-slate-900/50 p-4 text-xs leading-relaxed text-slate-500">
      ⚠️ 免責聲明：{DISCLAIMER}
    </p>
  );
}
