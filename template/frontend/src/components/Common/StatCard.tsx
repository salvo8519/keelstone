// Keelstone: one figure with its label, and a note under it when the figure needs one.
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"

interface StatCardProps {
  label: string
  value: string
  note?: string
}

export const StatCard = ({ label, value, note }: StatCardProps) => (
  <Card className="gap-2">
    <CardHeader>
      <CardTitle className="text-sm font-medium text-muted-foreground">
        {label}
      </CardTitle>
    </CardHeader>
    <CardContent>
      <p className="text-2xl font-semibold tabular-nums">{value}</p>
      {note && <p className="text-xs text-muted-foreground">{note}</p>}
    </CardContent>
  </Card>
)
