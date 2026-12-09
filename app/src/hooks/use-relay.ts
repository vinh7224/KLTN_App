import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

export interface RelayEvent {
  id: number;
  device_id: string;
  kind: string;
  value: number; // 1.0 (BẬT) hoặc 0.0 (TẮT)
  threshold: number | null;
  detected_at: number;
  cmd_id: string;
  cmd_sent_at: number | null;
  cmd_acked_at: number | null;
  verified: number | null; // 1: Đúng (khớp tiếp điểm), 0: Sai (lỗi tiếp điểm), null: Chờ phản hồi
  commanded_state?: "ON" | "OFF" | "PENDING" | null;
  verified_contact_state?: "ON" | "OFF" | "PENDING" | "TIMEOUT" | null;
  note: string | null;
}

export function useRelay() {
  const [activeCmdId, setActiveCmdId] = useState<string | null>(null);
  const [lastCommandedTarget, setLastCommandedTarget] = useState<"ON" | "OFF" | null>(null);
  const queryClient = useQueryClient();

  // 1. Mutation gửi lệnh điều khiển POST /relay (chỉ phát lệnh, không chốt ON/OFF hoàn tất)
  const sendCommand = useMutation({
    mutationFn: async (on: boolean) => {
      setLastCommandedTarget(on ? "ON" : "OFF");
      const res = await api<{ cmd_id: string; commanded_state?: string }>("/relay", {
        method: "POST",
        body: JSON.stringify({ on }),
      });
      return res;
    },
    onSuccess: (data) => {
      setActiveCmdId(data.cmd_id);
      queryClient.invalidateQueries({ queryKey: ["events"] });
      queryClient.invalidateQueries({ queryKey: ["relayHistory"] });
    },
  });

  // 2. Query kiểm tra trạng thái xác nhận tiếp điểm độc lập GET /relay/{cmd_id}
  const statusQuery = useQuery<RelayEvent | null>({
    queryKey: ["relay_cmd", activeCmdId],
    queryFn: async () => {
      if (!activeCmdId) return null;
      return await api<RelayEvent>(`/relay/${activeCmdId}`);
    },
    enabled: !!activeCmdId,
    refetchInterval: (query) => {
      const eventData = query.state.data;
      if (eventData && (eventData.cmd_acked_at != null || eventData.verified !== null)) {
        return false;
      }
      return 300; // Poll nhanh 300ms để đo chính xác trong cửa sổ 2000ms
    },
  });

  // 3. Ghi nhận lỗi phần cứng/kẹt tiếp điểm nếu quá 2000ms không khớp
  const reportTimeout = useMutation({
    mutationFn: async (cmdId: string) => {
      return await api(`/relay/${cmdId}/timeout`, { method: "POST" });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["relay_cmd", activeCmdId] });
      queryClient.invalidateQueries({ queryKey: ["relayHistory"] });
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });

  const relayStatus = statusQuery.data ?? null;
  const commandedState: "PENDING" | "ON" | "OFF" | null = sendCommand.isPending
    ? "PENDING"
    : relayStatus?.commanded_state ??
      (relayStatus ? (relayStatus.value === 1.0 ? "ON" : "OFF") : lastCommandedTarget);

  const verifiedContactState: "ON" | "OFF" | "PENDING" | "TIMEOUT" | null =
    relayStatus?.verified_contact_state ??
    (relayStatus?.cmd_acked_at != null
      ? relayStatus.verified === 1
        ? commandedState === "ON"
          ? "ON"
          : "OFF"
        : commandedState === "ON"
        ? "OFF"
        : "ON"
      : activeCmdId
      ? "PENDING"
      : null);

  return {
    sendCommand,
    reportTimeout,
    activeCmdId,
    setActiveCmdId,
    relayStatus,
    commandedState,
    verifiedContactState,
    isLoadingStatus: statusQuery.isLoading,
    isPendingCommand: sendCommand.isPending,
  };
}
