import { useId } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  Line,
  ComposedChart,
} from "recharts";
import { Empty } from "./ui";
export type Point = {
  label: string;
  value: number | null;
  best?: number | null;
};
export function Plot({
  points,
  target,
  bars = false,
  unit = "%",
  name = "Attendance",
  compare = false,
}: {
  points: Point[];
  target?: number;
  bars?: boolean;
  unit?: string;
  name?: string;
  compare?: boolean;
}) {
  const id = "fill" + useId().replaceAll(":", "");
  const hasData = points.some((p) => p.value !== null || p.best != null);
  if (!hasData) return <Empty>No recorded values for this view.</Empty>;
  const lower = Math.max(
    0,
    Math.floor(
      (Math.min(target ?? 100, ...points.map((p) => p.value ?? 100)) - 3) / 5,
    ) * 5,
  );
  const Chart = bars ? BarChart : compare ? ComposedChart : AreaChart;
  return (
    <div className="plot" aria-label={name + " in " + unit} role="group">
      <ResponsiveContainer
        width="100%"
        height="100%"
        minWidth={0}
        minHeight={0}
      >
        <Chart
          data={points}
          margin={{ top: 10, right: 18, bottom: 0, left: 0 }}
        >
          <defs>
            <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#34d399" stopOpacity=".31" />
              <stop offset="100%" stopColor="#34d399" stopOpacity=".015" />
            </linearGradient>
          </defs>
          <CartesianGrid
            stroke="#2b394f"
            strokeDasharray="3 4"
            vertical={false}
          />
          <XAxis
            dataKey="label"
            stroke="#9baac1"
            tickLine={false}
            axisLine={false}
            tickMargin={9}
            minTickGap={24}
            fontSize={11}
          />
          <YAxis
            width={46}
            stroke="#9baac1"
            tickLine={false}
            axisLine={false}
            domain={unit === "%" ? [bars ? 0 : lower, 100] : [0, "auto"]}
            unit={unit}
            fontSize={11}
          />
          <Tooltip
            cursor={{ stroke: "#728098", fill: "#243247" }}
            contentStyle={{
              background: "#0b1120",
              border: "1px solid #465670",
              borderRadius: 6,
            }}
            formatter={(v) => Number(v).toFixed(2) + unit}
          />
          {target !== undefined && (
            <ReferenceLine y={target} stroke="#fbbf24" strokeDasharray="6 5" />
          )}
          {bars ? (
            <Bar
              dataKey="value"
              name={name}
              fill="#76acff"
              radius={[3, 3, 0, 0]}
              maxBarSize={48}
              isAnimationActive={false}
            />
          ) : (
            <Area
              type="linear"
              dataKey="value"
              name={name}
              stroke="#34d399"
              strokeWidth={2.5}
              fill={"url(#" + id + ")"}
              dot={
                points.length <= 32
                  ? {
                      r: 3,
                      fill: "#34d399",
                      stroke: "#122034",
                      strokeWidth: 1.5,
                    }
                  : false
              }
              isAnimationActive={false}
            />
          )}
          {compare && (
            <Line
              dataKey="best"
              name="All attended"
              stroke="#76acff"
              dot={false}
              strokeWidth={2}
              strokeDasharray="4 4"
              isAnimationActive={false}
            />
          )}
        </Chart>
      </ResponsiveContainer>
    </div>
  );
}
export function Spark({ values, color }: { values: number[]; color: string }) {
  if (values.length < 2) return null;
  const min = Math.min(...values),
    span = Math.max(...values) - min || 1;
  return (
    <svg
      className="spark"
      viewBox="0 0 100 36"
      aria-hidden="true"
      preserveAspectRatio="none"
    >
      <title>
        {color === "#fbbf24"
          ? "Daily study on recorded days over the last two weeks"
          : "Cumulative attendance over the last 32 records"}
      </title>
      <polyline
        fill="none"
        stroke={color}
        strokeWidth="2"
        strokeLinejoin="round"
        points={values
          .map((v, i) =>
            [
              (i * 100) / (values.length - 1),
              31 - (26 * (v - min)) / span,
            ].join(","),
          )
          .join(" ")}
      />
    </svg>
  );
}
