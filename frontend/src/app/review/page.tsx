import * as React from "react";
import { ReviewDesk } from "@/components/reports/review-desk";
import { Skeleton } from "@/components/ui/skeleton";

export default function ReviewDeskPage() {
  return (
    <React.Suspense
      fallback={
        <div className="space-y-4">
          <Skeleton className="h-12 w-64" />
          <Skeleton className="h-64 w-full" />
        </div>
      }
    >
      <ReviewDesk />
    </React.Suspense>
  );
}
