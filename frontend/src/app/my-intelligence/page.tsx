import { PlaceholderPage } from "@/components/shared/placeholder-page";

export default function MyIntelligencePage() {
  return (
    <PlaceholderPage
      phase="V2.6"
      title="My Intelligence Workspace"
      summary="Personalised Solana watchlists, custom intelligence alert rules, private research requests, and user-controlled Telegram delivery are scheduled for V2.6."
      backendEndpoints={[
        "POST /api/v1/reports/{report_id}/submit-for-review (V1 preserved in /review)",
        "POST /api/v1/reports/{report_id}/publish/telegram (explicit user-controlled delivery)",
      ]}
      notes="Public editorial reports are published automatically and remain strictly separated from the V2.6 subscriber workspace and user-controlled distribution workflow."
    />
  );
}
