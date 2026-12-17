"use client"

import { useState } from "react"
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts"

import { Button } from "@/components/ui/button"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"

/**
 * Validated categorical order (scripts/validate_palette.js, light surface):
 * terracotta, blue, olive, plum. Status colours are not reused for series.
 */
export const SERIES = ["#c66a3d", "#2a7fc0", "#7a9a1e", "#b0508f"] as const

const AXIS = { stroke: "#77736d", fontSize: 11, tickLine: false, axisLine: false } as const
const GRID = "#eeeae4"

type Datum = Record<string, string | number | null>
export type Series = { key: string; label: string; format?: (v: number) => string }

function TooltipBox({
  active,
  payload,
  label,
  series,
  labelFormat,
}: {
  active?: boolean
  payload?: { dataKey?: string | number; value?: number; color?: string }[]
  label?: string | number
  series: Series[]
  labelFormat?: (l: string) => string
}) {
  if (!active || !payload?.length) return null
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-sm">
      <p className="mb-1 font-medium">{labelFormat ? labelFormat(String(label)) : label}</p>
      {payload.map((p) => {
        const s = series.find((x) => x.key === p.dataKey)
        return (
          <p key={String(p.dataKey)} className="flex items-center gap-2">
            <span className="inline-block size-2 rounded-sm" style={{ background: p.color }} />
            <span className="text-muted-foreground">{s?.label}</span>
            <span className="tabular ml-auto font-medium">{s?.format ? s.format(Number(p.value)) : p.value}</span>
          </p>
        )
      })}
    </div>
  )
}

/** Chart with a "Table" toggle so the numbers are always readable without colour. */
export function ChartFrame({
  data,
  xKey,
  series,
  xFormat,
  height = 240,
  children,
}: {
  data: Datum[]
  xKey: string
  series: Series[]
  xFormat?: (v: string) => string
  height?: number
  children: React.ReactNode
}) {
  const [table, setTable] = useState(false)
  return (
    <div>
      <div className="mb-2 flex justify-end">
        <Button variant="ghost" size="xs" onClick={() => setTable((t) => !t)} aria-pressed={table}>
          {table ? "Show chart" : "Show table"}
        </Button>
      </div>
      {table ? (
        <div className="max-h-72 overflow-auto rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="h-8 text-xs">{xKey === "name" ? "Name" : "Period"}</TableHead>
                {series.map((s) => (
                  <TableHead key={s.key} className="h-8 text-right text-xs">
                    {s.label}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.map((d, i) => (
                <TableRow key={i}>
                  <TableCell className="py-1.5 text-xs">{xFormat ? xFormat(String(d[xKey])) : d[xKey]}</TableCell>
                  {series.map((s) => (
                    <TableCell key={s.key} className="tabular py-1.5 text-right text-xs">
                      {s.format ? s.format(Number(d[s.key])) : d[s.key]}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : (
        <div style={{ height }} role="img" aria-label={`Chart of ${series.map((s) => s.label).join(", ")}`}>
          {children}
        </div>
      )}
    </div>
  )
}

export function TrendChart({
  data,
  xKey,
  series,
  xFormat,
  yFormat,
  height,
  area,
}: {
  data: Datum[]
  xKey: string
  series: Series[]
  xFormat?: (v: string) => string
  yFormat?: (v: number) => string
  height?: number
  area?: boolean
}) {
  const Chart = area ? AreaChart : LineChart
  return (
    <ChartFrame data={data} xKey={xKey} series={series} xFormat={xFormat} height={height}>
      <ResponsiveContainer width="100%" height="100%">
        <Chart data={data} margin={{ top: 8, right: 8, left: 4, bottom: 0 }}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey={xKey} {...AXIS} tickFormatter={xFormat} minTickGap={24} />
          <YAxis {...AXIS} width={64} tickFormatter={yFormat} />
          <Tooltip
            cursor={{ stroke: "#c9c3ba", strokeWidth: 1 }}
            content={(p) => <TooltipBox {...(p as object)} series={series} labelFormat={xFormat} />}
          />
          {series.length > 1 ? <Legend iconType="plainline" iconSize={12} wrapperStyle={{ fontSize: 12 }} /> : null}
          {series.map((s, i) =>
            area ? (
              <Area
                key={s.key}
                type="monotone"
                dataKey={s.key}
                name={s.label}
                stroke={SERIES[i]}
                fill={SERIES[i]}
                fillOpacity={0.08}
                isAnimationActive={false}
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 4, stroke: "#fff", strokeWidth: 2 }}
              />
            ) : (
              <Line
                key={s.key}
                type="monotone"
                dataKey={s.key}
                name={s.label}
                stroke={SERIES[i]}
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
                activeDot={{ r: 4, stroke: "#fff", strokeWidth: 2 }}
              />
            ),
          )}
        </Chart>
      </ResponsiveContainer>
    </ChartFrame>
  )
}

/** Horizontal bars for ranked categories (labels stay readable on narrow screens). */
export function RankBarChart({
  data,
  series,
  height,
  valueFormat,
}: {
  data: Datum[]
  series: Series
  height?: number
  valueFormat?: (v: number) => string
}) {
  const h = height ?? Math.max(160, data.length * 30 + 24)
  return (
    <ChartFrame data={data} xKey="name" series={[series]} height={h}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} layout="vertical" margin={{ top: 0, right: 16, left: 0, bottom: 0 }} barCategoryGap={6}>
          <CartesianGrid stroke={GRID} horizontal={false} />
          <XAxis type="number" {...AXIS} tickFormatter={valueFormat} allowDecimals={!!valueFormat} />
          <YAxis type="category" dataKey="name" {...AXIS} width={140} tick={{ fontSize: 11, fill: "#242424" }} />
          <Tooltip cursor={{ fill: "#f4ece6" }} content={(p) => <TooltipBox {...(p as object)} series={[series]} />} />
          <Bar dataKey={series.key} name={series.label} fill={SERIES[0]} radius={[0, 4, 4, 0]} maxBarSize={18} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  )
}

export function ColumnChart({
  data,
  xKey,
  series,
  xFormat,
  yFormat,
  height,
}: {
  data: Datum[]
  xKey: string
  series: Series[]
  xFormat?: (v: string) => string
  yFormat?: (v: number) => string
  height?: number
}) {
  return (
    <ChartFrame data={data} xKey={xKey} series={series} xFormat={xFormat} height={height}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, left: 4, bottom: 0 }} barGap={2}>
          <CartesianGrid stroke={GRID} vertical={false} />
          <XAxis dataKey={xKey} {...AXIS} tickFormatter={xFormat} minTickGap={16} />
          <YAxis {...AXIS} width={48} tickFormatter={yFormat} allowDecimals={false} />
          <Tooltip cursor={{ fill: "#f4ece6" }} content={(p) => <TooltipBox {...(p as object)} series={series} labelFormat={xFormat} />} />
          {series.length > 1 ? <Legend iconType="square" iconSize={10} wrapperStyle={{ fontSize: 12 }} /> : null}
          {series.map((s, i) => (
            <Bar key={s.key} dataKey={s.key} name={s.label} fill={SERIES[i]} radius={[4, 4, 0, 0]} maxBarSize={28} isAnimationActive={false} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </ChartFrame>
  )
}
