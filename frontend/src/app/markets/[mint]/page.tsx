import { TokenDetail } from "@/components/markets/token-detail";

export default async function TokenDetailPage({
  params,
}: {
  params: Promise<{ mint: string }>;
}) {
  const { mint } = await params;
  return <TokenDetail mint={mint} />;
}
