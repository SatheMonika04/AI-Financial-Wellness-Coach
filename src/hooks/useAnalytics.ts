import { useQuery } from "@tanstack/react-query";
import type { PeriodKey } from "@/types";
import { analyticsService } from "@/services/analyticsService";

export function useAnalyticsOverview(period: PeriodKey, months: number) {
  return useQuery({
    queryKey: ["analytics-overview", period, months],
    queryFn: () => analyticsService.overview(period, months),
    retry: false,
  });
}

export function useAnalyticsPage(period: PeriodKey) {
  return useQuery({
    queryKey: ["analytics-page", period],
    queryFn: async () => {
      const [overview, weekday, merchants, recurring, narrative, largest] = await Promise.all([
        analyticsService.overview(period, period === "last_12_months" ? 12 : 6),
        analyticsService.weekday(period),
        analyticsService.merchants(period),
        analyticsService.recurring(),
        analyticsService.narrative(period),
        analyticsService.largest(period),
      ]);
      return { overview, weekday, merchants, recurring, narrative, largest };
    },
    retry: false,
  });
}
