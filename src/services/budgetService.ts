import type { BudgetCategory, BudgetRecommendationResponse, ExpenseCategory } from "@/types";
import { apiClient, ENDPOINTS } from "./apiClient";

export interface BudgetDetails {
  items: {
    category: ExpenseCategory;
    monthlyLimit: number | null;
    spent: number;
    remaining: number | null;
    percentUsed: number | null;
    status: "ok" | "warning" | "over" | "no_limit";
  }[];
  totalBudget: number;
  totalSpent: number;
  nearOrOverCount: number;
  monthlyIncome: { value: number | null; source: "profile" | "estimated_from_transactions" | null };
  meta: {
    period: { label: string; start: string | null; end: string | null };
    isStale: boolean;
    hasData: boolean;
  };
}

export interface BudgetService {
  list(): Promise<{ category: BudgetCategory; monthlyLimit: number }[]>;
  details(): Promise<BudgetDetails>;
  put(category: BudgetCategory, monthlyLimit: number): Promise<unknown>;
  remove(category: BudgetCategory): Promise<void>;
  getRecommendations(): Promise<BudgetRecommendationResponse>;
}

const http: BudgetService = {
  list: () => apiClient.get(ENDPOINTS.budgets),
  details: () => apiClient.get<BudgetDetails>(`${ENDPOINTS.budgets}?details=true`),
  put: (category, monthlyLimit) => apiClient.put(ENDPOINTS.budget(category), { monthlyLimit }),
  remove: (category) => apiClient.delete(ENDPOINTS.budget(category)),
  getRecommendations: () => apiClient.get(ENDPOINTS.budgetRecommendations),
};

export const budgetService = http;
