import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { X } from "lucide-react";
import { useWatchOverlays, WatchDrawer } from "./WatchOverlays";

export type MobileSheetProps = {
  title: string;
  className?: string;
  description?: ReactNode;
  headerActions?: ReactNode;
  dirty?: boolean;
  open?: boolean;
  fullHeight?: boolean;
  retain?: boolean;
  dismissible?: boolean;
  close(): void;
  onBack?(): void;
  onClosed?(): void;
  children: ReactNode;
};

export default function MobileSheet(props: MobileSheetProps) {
  const watch = useWatchOverlays();
  if (watch) return <WatchDrawer {...props} />;
  return props.open === false ? null : <NativeMobileSheet {...props} />;
}

function NativeMobileSheet({
  title,
  className,
  description,
  dirty = false,
  onBack,
  close,
  children,
}: MobileSheetProps) {
  const dialog = useRef<HTMLDialogElement>(null),
    label = useId();
  const current = useRef({ dirty, close, onBack });
  const [discard, setDiscard] = useState(false);
  current.current = { dirty, close, onBack };
  const leave = () => {
    if (current.current.dirty) setDiscard(true);
    else current.current.close();
  };
  useEffect(() => {
    const value = dialog.current!;
    value.showModal();
    const back = (event: Event) => {
      if (
        [...document.querySelectorAll("dialog.mobile-sheet[open]")].at(-1) !==
        value
      )
        return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!current.current.dirty && current.current.onBack) current.current.onBack();
      else leave();
    };
    addEventListener("mw-mobile-back", back, true);
    return () => {
      removeEventListener("mw-mobile-back", back, true);
      value.close();
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className={className ? `mobile-sheet ${className}` : "mobile-sheet"}
      aria-labelledby={label}
      data-mobile-dirty={dirty || undefined}
      onCancel={(event) => {
        event.preventDefault();
        leave();
      }}
    >
      <header>
        <div>
          <h2 id={label}>{title}</h2>
          {description && <p className="mobile-sheet-description">{description}</p>}
        </div>
        <button aria-label="关闭" onClick={leave}>
          <X aria-hidden="true" />
        </button>
      </header>
      <div className="mobile-sheet-body">{children}</div>
      {discard && <MobileSheet title="放弃本次修改？" close={() => setDiscard(false)}>
        <p className="mobile-hint">更改尚未提交。放弃后不会恢复草稿，已保存的数据保持不变。</p>
        <div className="mobile-sheet-actions">
          <button className="primary" onClick={() => setDiscard(false)}>继续编辑</button>
          <button onClick={() => current.current.close()}>放弃修改</button>
        </div>
      </MobileSheet>}
    </dialog>
  );
}
