import React, { useMemo } from "react";
import { View, Text, StyleSheet, useWindowDimensions, Platform } from "react-native";
import { LineChart } from "react-native-gifted-charts";
import { useAppTheme } from "@/lib/theme-context";

export type Pt = { slot: number; value: number | null; label?: string };

export interface LegendItem {
  label: string;
  color: string;
  style?: "solid" | "dashed" | "dotted";
}

interface PowerChartProps {
  points: Pt[];
  color?: string;
  points2?: Pt[];
  color2?: string;
  strokeDashArray2?: number[];
  points3?: Pt[];
  color3?: string;
  strokeDashArray3?: number[];
  maxValue?: number;
  height?: number;
  unit?: string;
  showPeak?: boolean;
  legend?: LegendItem[];
  isContinuous48h?: boolean;
}

export function PowerChart({
  points,
  color,
  points2,
  color2,
  strokeDashArray2,
  points3,
  color3,
  strokeDashArray3,
  maxValue,
  height = 200,
  unit = " W",
  legend,
  isContinuous48h = false,
}: PowerChartProps) {
  const { width } = useWindowDimensions();
  const { colors, isDark } = useAppTheme();
  const chartColor = color || colors.accent;
  const line2Color = color2 || colors.primary;
  const line3Color = color3 || colors.warning;

  const chartWidth = useMemo(() => {
    const containerMax = Math.min(width, 1100);
    return Math.max(260, containerMax - 88);
  }, [width]);

  const {
    peak,
    avg,
    hasAnyValid,
    chartData,
    chartData2,
    chartData3,
    lineSegments1,
    endIndex1,
    startIndex2,
    endIndex2,
    startIndex3,
    endIndex3,
  } = useMemo(() => {
    if (!points || points.length === 0) {
      return {
        peak: 0,
        avg: 0,
        hasAnyValid: false,
        chartData: [],
        chartData2: undefined,
        chartData3: undefined,
        lineSegments1: undefined,
        endIndex1: undefined,
        startIndex2: undefined,
        endIndex2: undefined,
        startIndex3: undefined,
        endIndex3: undefined,
      };
    }

    // ----------------------------------------------------
    // Continuous 48h mode: [Past 24h] -> [Anchor/Now] -> [Forecast 24h]
    // ----------------------------------------------------
    if (isContinuous48h && points2 && points2.length > 0) {
      let maxVal = -Infinity;
      let sum = 0;
      let validCnt = 0;

      for (const p of points) {
        if (p.value != null) {
          if (p.value > maxVal) maxVal = p.value;
          sum += p.value;
          validCnt++;
        }
      }
      for (const p of points2) {
        if (p.value != null && p.value > maxVal) maxVal = p.value;
      }
      if (points3) {
        for (const p of points3) {
          if (p.value != null && p.value > maxVal) maxVal = p.value;
        }
      }

      const calculatedAvg = validCnt > 0 ? sum / validCnt : 0;

      const stepPast = points.length > 96 ? Math.ceil(points.length / 48) : 1;
      const sampledPast = stepPast > 1 ? points.filter((_, idx) => idx % stepPast === 0) : points;

      const stepFut = points2.length > 96 ? Math.ceil(points2.length / 48) : 1;
      const sampledFut2 = stepFut > 1 ? points2.filter((_, idx) => idx % stepFut === 0) : points2;

      const validPastPoints = sampledPast.filter((p) => p.value != null);
      const anchorVal = validPastPoints.length > 0 ? validPastPoints[validPastPoints.length - 1].value! : 0;
      const continuousPoints = [...sampledPast, ...sampledFut2];

      const pastLen = sampledPast.length;
      const totalLen = continuousPoints.length;
      const labelInterval = Math.max(1, Math.floor(totalLen / 6));

      const formatted1 = continuousPoints.map((p, i) => {
        const isLabelPoint = i % labelInterval === 0 || i === pastLen - 1 || i === totalLen - 1;
        const timeStr = new Date(p.slot * 1000).toLocaleTimeString("vi-VN", {
          hour: "2-digit",
          minute: "2-digit",
        });

        const isPast = i < pastLen;
        const val = isPast ? (p.value ?? 0) : anchorVal;
        return {
          value: Math.round(val * 10) / 10,
          label: isLabelPoint ? timeStr : "",
          hideDataPoint: true,
        };
      });

      const formatted2 = continuousPoints.map((p) => ({
        value: Math.round((p.value ?? 0) * 10) / 10,
        hideDataPoint: true,
      }));

      let formatted3: any[] | undefined = undefined;
      if (points3 && points3.length > 0) {
        const sampledFut3 = stepFut > 1 ? points3.filter((_, idx) => idx % stepFut === 0) : points3;
        formatted3 = continuousPoints.map((_, i) => {
          if (i < pastLen - 1) {
            return { value: Math.round(anchorVal * 10) / 10, hideDataPoint: true };
          }
          const futIdx = i - (pastLen - 1);
          const p = futIdx < sampledFut3.length ? sampledFut3[futIdx] : null;
          return {
            value: Math.round((p?.value ?? anchorVal) * 10) / 10,
            hideDataPoint: true,
          };
        });
      }

      return {
        peak: maxVal === -Infinity ? 0 : Math.max(0, maxVal),
        avg: Math.round(calculatedAvg * 10) / 10,
        hasAnyValid: validCnt > 0 || points2.some((p) => p.value != null),
        chartData: formatted1,
        chartData2: formatted2,
        chartData3: formatted3,
        lineSegments1: undefined,
        endIndex1: pastLen - 1,
        startIndex2: pastLen - 1,
        endIndex2: totalLen - 1,
        startIndex3: formatted3 ? pastLen - 1 : undefined,
        endIndex3: formatted3 ? totalLen - 1 : undefined,
      };
    }

    // ----------------------------------------------------
    // Standard / Gap-Aware Mode (e.g. History with null gaps, Forecast vs Actual)
    // ----------------------------------------------------
    let maxVal = -Infinity;
    let sum = 0;
    let validCnt = 0;

    for (const p of points) {
      if (p.value != null) {
        if (p.value > maxVal) maxVal = p.value;
        sum += p.value;
        validCnt++;
      }
    }
    if (points2) {
      for (const p of points2) {
        if (p.value != null && p.value > maxVal) maxVal = p.value;
      }
    }
    if (points3) {
      for (const p of points3) {
        if (p.value != null && p.value > maxVal) maxVal = p.value;
      }
    }

    const calculatedAvg = validCnt > 0 ? sum / validCnt : 0;

    const step = points.length > 120 ? Math.ceil(points.length / 90) : 1;
    const sampled = step > 1 ? points.filter((_, idx) => idx % step === 0) : points;
    const labelInterval = Math.max(1, Math.floor(sampled.length / 6));

    // Build transparent lineSegments wherever value === null (no interpolation across gaps)
    const segments: { startIndex: number; endIndex: number; color: string }[] = [];
    const formatted = sampled.map((p, i) => {
      const isLabelPoint = i % labelInterval === 0 || i === sampled.length - 1;
      const timeStr = new Date(p.slot * 1000).toLocaleTimeString("vi-VN", {
        hour: "2-digit",
        minute: "2-digit",
      });
      const isMissing = p.value == null;

      if (isMissing) {
        if (i > 0) {
          segments.push({ startIndex: i - 1, endIndex: i, color: "transparent" });
        }
        if (i < sampled.length - 1) {
          segments.push({ startIndex: i, endIndex: i + 1, color: "transparent" });
        }
      }

      return {
        value: isMissing ? 0 : Math.round(p.value! * 10) / 10,
        label: isLabelPoint ? timeStr : "",
        isMissing,
        hideDataPoint: isMissing,
      };
    });

    let formatted2: any[] | undefined = undefined;
    if (points2 && points2.length > 0) {
      const sampled2 = step > 1 ? points2.filter((_, idx) => idx % step === 0) : points2;
      formatted2 = sampled2.map((p) => ({
        value: p.value == null ? 0 : Math.round(p.value * 10) / 10,
        isMissing: p.value == null,
        hideDataPoint: p.value == null,
      }));
    }

    let formatted3: any[] | undefined = undefined;
    if (points3 && points3.length > 0) {
      const sampled3 = step > 1 ? points3.filter((_, idx) => idx % step === 0) : points3;
      formatted3 = sampled3.map((p) => ({
        value: p.value == null ? 0 : Math.round(p.value * 10) / 10,
        isMissing: p.value == null,
        hideDataPoint: p.value == null,
      }));
    }

    return {
      peak: maxVal === -Infinity ? 0 : Math.max(0, maxVal),
      avg: Math.round(calculatedAvg * 10) / 10,
      hasAnyValid: validCnt > 0 || (points2?.some((p) => p.value != null) ?? false),
      chartData: formatted,
      chartData2: formatted2,
      chartData3: formatted3,
      lineSegments1: segments.length > 0 ? segments : undefined,
      endIndex1: undefined,
      startIndex2: undefined,
      endIndex2: undefined,
      startIndex3: undefined,
      endIndex3: undefined,
    };
  }, [points, points2, points3, isContinuous48h]);

  if (!points || points.length === 0 || !hasAnyValid) {
    return (
      <View
        style={[
          styles.emptyContainer,
          {
            height,
            backgroundColor: colors.surfaceSubtle,
            borderColor: colors.border,
          },
        ]}
      >
        <Text style={[styles.emptyText, { color: colors.textSecondary }]}>
          Chưa có dữ liệu hợp lệ ghi nhận
        </Text>
      </View>
    );
  }

  const computedMax = maxValue ?? Math.ceil(Math.max(10, peak * 1.15) / 50) * 50;
  const spacing = chartData.length > 1 ? chartWidth / (chartData.length - 1) : chartWidth;

  return (
    <View style={styles.container}>
      {/* Legend & Summary Bar */}
      <View style={styles.summaryBar}>
        <View style={styles.statsGroup}>
          <Text style={[styles.statText, { color: colors.textSecondary }]}>
            Đỉnh: <Text style={{ color: colors.text, fontWeight: "600" }}>{peak.toFixed(1)}{unit}</Text>
          </Text>
          <Text style={[styles.statDivider, { color: colors.border }]}>·</Text>
          <Text style={[styles.statText, { color: colors.textSecondary }]}>
            Trung bình: <Text style={{ color: colors.text, fontWeight: "600" }}>{avg.toFixed(1)}{unit}</Text>
          </Text>
        </View>

        {legend && legend.length > 0 && (
          <View style={styles.legendContainer}>
            {legend.map((item, idx) => (
              <View key={idx} style={styles.legendItem}>
                <View
                  style={[
                    styles.legendIndicator,
                    {
                      borderColor: item.color,
                      borderStyle: item.style === "dashed" ? "dashed" : item.style === "dotted" ? "dotted" : "solid",
                      borderBottomWidth: 2,
                    },
                  ]}
                />
                <Text style={[styles.legendLabel, { color: colors.textSecondary }]}>
                  {item.label}
                </Text>
              </View>
            ))}
          </View>
        )}
      </View>

      {/* Chart Canvas */}
      <View style={styles.chartWrapper}>
        <LineChart
          data={chartData}
          {...(chartData2 ? { data2: chartData2 } : {})}
          {...(chartData3 ? { data3: chartData3 } : {})}
          {...(lineSegments1 ? { lineSegments: lineSegments1 } : {})}
          endIndex1={endIndex1}
          startIndex2={startIndex2}
          endIndex2={endIndex2}
          {...(startIndex3 != null ? { startIndex3, endIndex3 } : {})}
          width={chartWidth}
          height={height}
          initialSpacing={4}
          spacing={spacing}
          thickness={1.8}
          color={chartColor}
          color1={chartColor}
          color2={line2Color}
          color3={line3Color}
          thickness1={1.8}
          thickness2={1.8}
          thickness3={1.6}
          strokeDashArray1={undefined}
          strokeDashArray2={strokeDashArray2 ?? [6, 4]}
          strokeDashArray3={strokeDashArray3 ?? [2, 3]}
          hideDataPoints
          hideDataPoints1
          hideDataPoints2
          hideDataPoints3
          areaChart={!chartData2 && !isContinuous48h && !lineSegments1}
          startFillColor={chartColor}
          endFillColor={chartColor}
          startOpacity={isDark ? 0.15 : 0.08}
          endOpacity={0.0}
          maxValue={computedMax}
          noOfSections={4}
          yAxisColor="transparent"
          xAxisColor={colors.border}
          yAxisLabelSuffix={unit}
          yAxisLabelWidth={50}
          yAxisTextStyle={{ color: colors.textSecondary, fontSize: 10 }}
          xAxisLabelTextStyle={{ color: colors.textSecondary, fontSize: 10 }}
          rulesType="solid"
          rulesColor={colors.border}
          pointerConfig={{
            pointerStripColor: colors.border,
            pointerStripWidth: 1,
            pointerColor: chartColor,
            radius: 3,
            pointerLabelWidth: 100,
            pointerLabelHeight: 42,
            autoAdjustPointerLabelPosition: true,
            pointerLabelComponent: (items: any) => {
              const item = items[0];
              return (
                <View
                  style={[
                    styles.tooltip,
                    {
                      backgroundColor: colors.surface,
                      borderColor: colors.border,
                    },
                  ]}
                >
                  <Text style={[styles.tooltipTime, { color: colors.textSecondary }]}>
                    {item.label || "Thời điểm"}
                  </Text>
                  <Text style={[styles.tooltipVal, { color: item.isMissing ? colors.warning : colors.text }]}>
                    {item.isMissing ? "Thiếu dữ liệu" : `${item.value} ${unit}`}
                  </Text>
                </View>
              );
            },
          }}
        />
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    width: "100%",
    gap: 8,
  },
  summaryBar: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 8,
  },
  statsGroup: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
  },
  statText: {
    fontSize: 12,
  },
  statDivider: {
    fontSize: 12,
  },
  legendContainer: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: 12,
  },
  legendItem: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
  },
  legendIndicator: {
    width: 16,
    height: 0,
  },
  legendLabel: {
    fontSize: 11,
  },
  chartWrapper: {
    overflow: "hidden",
    paddingTop: 4,
  },
  tooltip: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 4,
    borderWidth: 1,
    alignItems: "center",
  },
  tooltipTime: {
    fontSize: 9,
  },
  tooltipVal: {
    fontSize: 11,
    fontWeight: "600",
    fontFamily: Platform.select({ default: "monospace" }),
  },
  emptyContainer: {
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 6,
    borderWidth: 1,
    padding: 16,
  },
  emptyText: {
    fontSize: 13,
  },
});
