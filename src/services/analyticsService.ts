import type { BudgetCategory, Category, PeriodKey } from "@/types";
import { apiClient } from "./apiClient";

export interface PeriodMeta {
  period: { label: string; start: string | null; end: string | null };
  requestedPeriod: string;
  dataRange: { first: string | null; last: string | null };
  isStale: boolean;
  anchoredTo: string | null;
  hasData: boolean;
  reason: string | null;
}

export interface MetricValue {
  value: number | string | null;
  previous: number | string | null;
  changePct: number | null;
}

export interface AnalyticsOverview {
  kpis: { metrics: Record<string, MetricValue>; meta: PeriodMeta };
  monthly: {
    items: {
      month: string;
      label: string;
      income: number;
      expenses: number;
      net: number;
      savingsRate: number | null;
    }[];
    meta: PeriodMeta;
  };
  categories: {
    items: {
      category: Category;
      amount: number;
      percent: number;
      count: number;
      previousAmount: number;
      changePct: number | null;
    }[];
    meta: PeriodMeta;
  };
  trend: {
    items: { date: string; amount: number; cumulative: number; rolling7DayAverage: number }[];
    meta: PeriodMeta;
  };
  recentTransactions: {
    id: string;
    date: string;
    merchant: string;
    description: string;
    category: Category;
    type: "income" | "expense";
    amount: number;
    paymentMethod: string | null;
    status: string;
  }[];
  topAnomalies: { transactionId: string; severity: string | null; reasons: string[] }[];
  anomalyCount: number;
  budgetHealth: {
    totalBudget: number;
    totalSpent: number;
    categories: {
      category: BudgetCategory;
      spent: number;
      limit: number | null;
      remaining: number | null;
      percentUsed: number | null;
      status: "ok" | "warning" | "over" | "no_limit";
    }[];
    monthlyIncome: {
      value: number | null;
      source: "profile" | "estimated_from_transactions" | null;
    };
  };
  forecastPreview: {
    status: "ready" | "insufficient_data";
    forecastStartsOn?: string;
    isStale?: boolean;
    daysAvailable?: number;
    daysRequired?: number;
    points: { date: string; predicted: number; lower: number; upper: number }[];
  };
  insights: {
    id: string;
    type: string;
    title: string;
    body: string;
    severity: string;
    metric: string;
    value: number | string;
    period: string;
  }[];
  meta: PeriodMeta;
}

export const periodParam: Record<PeriodKey, string> = {
  latest: "latest",
  this_month: "this_month",
  last_month: "last_month",
  last_3_months: "3m",
  last_6_months: "6m",
  last_12_months: "12m",
};

export const analyticsService = {
  overview: (period: PeriodKey, months: number) =>
    apiClient.get<AnalyticsOverview>(
      `/api/analytics/overview?period=${periodParam[period]}&months=${months}`,
    ),
  monthly: (months: 3 | 6 | 12) =>
    apiClient.get<{ items: AnalyticsOverview["monthly"]["items"]; meta: PeriodMeta }>(
      `/api/analytics/monthly?months=${months}`,
    ),
  categories: (period: PeriodKey) =>
    apiClient.get<{
      items: (Omit<AnalyticsOverview["categories"]["items"][number], "category"> & {
        category: Category;
      })[];
      meta: PeriodMeta;
    }>(`/api/analytics/categories?period=${periodParam[period]}`),
  weekday: (period: PeriodKey) =>
    apiClient.get<{
      items: { weekday: number; label: string; average: number | null; occurrences: number }[];
      excludedCategories: string[];
      meta: PeriodMeta;
    }>(`/api/analytics/weekday?period=${periodParam[period]}`),
  merchants: (period: PeriodKey) =>
    apiClient.get<{
      items: {
        merchant: string;
        total: number;
        count: number;
        avgTicket: number;
        category: Category;
      }[];
      meta: PeriodMeta;
    }>(`/api/analytics/merchants?period=${periodParam[period]}`),
  recurring: () =>
    apiClient.get<{
      items: {
        merchant: string;
        category: Category;
        monthlyCost: number;
        occurrences: number;
        cadence: string;
      }[];
      meta: PeriodMeta;
    }>("/api/analytics/recurring?period=all"),
  narrative: (period: PeriodKey) =>
    apiClient.get<{
      text: string;
      hasComparison: boolean;
      changeAmount?: number;
      changePct?: number;
      meta: PeriodMeta;
    }>(`/api/analytics/narrative?period=${periodParam[period]}`),
  largest: (period: PeriodKey) =>
    apiClient.get<{
      items: {
        id: string;
        date: string;
        merchant: string;
        description: string;
        category: Category;
        amount: number;
      }[];
      meta: PeriodMeta;
    }>(`/api/analytics/largest?period=${periodParam[period]}`),
};
