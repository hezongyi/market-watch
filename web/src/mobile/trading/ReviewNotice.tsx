import { Info, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

export function ReviewNotice({title,children,tone="info"}:{
  title:ReactNode; children?:ReactNode; tone?:"info"|"warning"|"error";
}) {
  const Icon=tone==="info"?Info:TriangleAlert;
  return <section className="review-notice" data-tone={tone} role={tone==="error"?"alert":"status"}>
    <Icon size={19} aria-hidden="true"/>
    <div><strong>{title}</strong>{children}</div>
  </section>;
}
