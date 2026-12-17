import {
  BarChart3Icon,
  BoxesIcon,
  CheckCircle2Icon,
  IndianRupeeIcon,
  LayoutDashboardIcon,
  MessageSquareIcon,
  PackageIcon,
  SettingsIcon,
  ShoppingCartIcon,
  StoreIcon,
} from "lucide-react"

export type NavItem = { href: string; label: string; icon: React.ComponentType<{ className?: string }> }

export const NAV: NavItem[] = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboardIcon },
  { href: "/dashboard/orders", label: "Orders", icon: ShoppingCartIcon },
  { href: "/dashboard/retailers", label: "Retailers", icon: StoreIcon },
  { href: "/dashboard/products", label: "Products", icon: PackageIcon },
  { href: "/dashboard/inventory", label: "Inventory", icon: BoxesIcon },
  { href: "/dashboard/approvals", label: "Approvals", icon: CheckCircle2Icon },
  { href: "/dashboard/conversations", label: "Conversations", icon: MessageSquareIcon },
  { href: "/dashboard/credit", label: "Credit & Payments", icon: IndianRupeeIcon },
  { href: "/dashboard/analytics", label: "Analytics", icon: BarChart3Icon },
  { href: "/dashboard/settings", label: "Settings", icon: SettingsIcon },
]

export function activeItem(pathname: string): NavItem | undefined {
  return [...NAV].sort((a, b) => b.href.length - a.href.length).find((i) => pathname === i.href || pathname.startsWith(`${i.href}/`))
}
