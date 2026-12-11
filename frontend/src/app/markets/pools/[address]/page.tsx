import { PoolDetail } from "@/components/markets/pool-detail";

export default async function PoolDetailPage({
  params,
}: {
  params: Promise<{ address: string }>;
}) {
  const { address } = await params;
  return <PoolDetail address={address} />;
}
