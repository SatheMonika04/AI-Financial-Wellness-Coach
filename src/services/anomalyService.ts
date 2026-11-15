import type { AnomalyReviewStatus, AnomalyResult, AnomalyRunSummary, StoredAnomalyResult, Transaction } from "@/types";
import { apiClient, ENDPOINTS } from "./apiClient";

export interface AnomalyService {
  runDetection(
    transactions: Transaction[],
  ): Promise<AnomalyRunSummary & { results: (AnomalyResult & { id: string })[] }>;
  listStored(): Promise<StoredAnomalyResult[]>;
  updateReview(id: string, status: AnomalyReviewStatus, note?: string): Promise<void>;
}

const http: AnomalyService = {
  runDetection: (transactions) =>
    apiClient.post(ENDPOINTS.anomalies, { transaction_ids: transactions.map((t) => t.id) }),
  listStored: () => apiClient.get(ENDPOINTS.anomalies),
  updateReview: (id, status, note) =>
    apiClient.patch(ENDPOINTS.anomalyReview(id), { status, note }),
};

export const anomalyService = http;
