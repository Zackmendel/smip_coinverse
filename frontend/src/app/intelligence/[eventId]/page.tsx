import { IntelligenceEventDetail } from "@/components/intelligence/event-detail";

export default async function IntelligenceEventDetailPage({
  params,
}: {
  params: Promise<{ eventId: string }>;
}) {
  const { eventId } = await params;
  return <IntelligenceEventDetail eventId={eventId} />;
}
