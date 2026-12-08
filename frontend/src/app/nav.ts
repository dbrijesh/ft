import { Banknote, FolderSync, Landmark, LayoutDashboard, ServerCog, UserCog, Users, type LucideIcon } from "lucide-react";

/** Server sends the menu (entitled items only); this maps its icon names to Lucide icons. */
export const NAV_ICONS: Record<string, LucideIcon> = {
  "layout-dashboard": LayoutDashboard,
  landmark: Landmark,
  banknote: Banknote,
  "folder-sync": FolderSync,
  users: Users,
  "user-cog": UserCog,
  "server-cog": ServerCog,
};
