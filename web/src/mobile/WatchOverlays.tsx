import {
  createContext, useContext, useEffect, useMemo, useRef, useState,
  type ReactNode, type RefObject,
} from "react";
import { Dialog } from "@base-ui/react/dialog";
import { Drawer as DrawerPrimitive } from "@base-ui/react/drawer";
import { ArrowLeft, X } from "lucide-react";
import { Drawer, DrawerContent, DrawerTitle, DrawerDescription } from "./components/ui/drawer";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "./components/ui/alert-dialog";
import { HeaderIconButton } from "./components/HeaderIconButton";
import type { MobileSheetProps } from "./MobileSheet";

// Opt-in page providers keep portals inside the current theme and mobile control scope.
const OverlayActive = createContext(true);
export const useOverlayActive = () => useContext(OverlayActive);

const WatchOverlays = createContext<{ container: HTMLDivElement | null; suspended:boolean } | null>(null);
export const useWatchOverlays = () => useContext(WatchOverlays);
export const MOBILE_OVERLAYS = 'dialog.mobile-sheet[open], [data-mobile-overlay="true"]';

export function WatchOverlaysProvider({ children,suspended=false }: { children: ReactNode; suspended?:boolean }) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const value = useMemo(() => ({ container,suspended }), [container,suspended]);
  return <WatchOverlays.Provider value={value}>
    {children}
    <div className="mobile-overlays" ref={setContainer} />
  </WatchOverlays.Provider>;
}

export function useOverlayBack(element: RefObject<HTMLElement | null>, leave: () => void) {
  const latest = useRef(leave);
  latest.current = leave;
  useEffect(() => {
    const back = (event: Event) => {
      if ([...document.querySelectorAll(MOBILE_OVERLAYS)].at(-1) !== element.current) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      latest.current();
    };
    addEventListener("mw-mobile-back", back, true);
    return () => removeEventListener("mw-mobile-back", back, true);
  }, [element]);
}

/** Modal page with a fixed header. Unlike a sheet it has no drag-to-dismiss gesture. */
export function MobileFullPage({
  title, open, close, onClosed, headerActions, onBack, dirty, dismissible = true, children, suspended = false,
}: Pick<MobileSheetProps, "title" | "headerActions" | "onBack" | "close" | "onClosed" | "dirty" | "dismissible" | "children"> & { open: boolean; suspended?: boolean }) {
  const host = useWatchOverlays();
  const popup = useRef<HTMLDivElement>(null);
  const [discard, setDiscard] = useState(false);
  const leave = () => {
    if (!open || !dismissible) return;
    if(onBack) return onBack();
    if (dirty) setDiscard(true);
    else close();
  };
  useOverlayBack(popup, leave);
  if (!host?.container) return null;
  return (
    <Dialog.Root open={open && !suspended} onOpenChange={(next, details) => {
      if (!next) {
        if (dirty || onBack || !dismissible) details.cancel();
        leave();
      }
    }} onOpenChangeComplete={next => { if (!next && !suspended) onClosed?.(); }}>
      <Dialog.Portal container={host.container} keepMounted={open}>
        <Dialog.Popup ref={popup} initialFocus={popup} className="mobile-control-drawer mobile-full-page"
          data-mobile-overlay={(open && !suspended) || undefined} data-mobile-dirty={(open && dirty) || undefined}>
          <header className="mobile-drawer-header">
            <HeaderIconButton icon={ArrowLeft} label="返回" disabled={!dismissible} onClick={leave} />
            <Dialog.Title>{title}</Dialog.Title>{headerActions}
          </header>
          <div className="mobile-drawer-scroll">
            <OverlayActive.Provider value={open && !suspended}>{children}</OverlayActive.Provider>
          </div>
          {discard && <WatchConfirm title="放弃本次修改？" description="本次更改尚未保存，放弃后将丢失。"
            actionLabel="放弃修改" cancelLabel="继续编辑" destructive onClose={() => setDiscard(false)}
            onAccept={() => { setDiscard(false); close(); }} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function WatchDrawer(props: MobileSheetProps) {
  const host = useWatchOverlays();
  const suspended = !!host?.suspended && props.open!==false;
  const open = !suspended && props.open!==false;
  const retain = suspended || props.retain;
  // Keep the last open view during exit; don't flash another panel or empty its form.
  const lastOpen = useRef(props);
  if (open) lastOpen.current = props;
  const { title, className, description, headerActions, children, dirty, close, onClosed, fullHeight, dismissible = true } = lastOpen.current;
  const popup = useRef<HTMLDivElement>(null);
  const opened = useRef(false);
  if (open) opened.current = true;
  const [discard, setDiscard] = useState(false);
  const leave = () => {
    if (!open || !dismissible) return;
    if (dirty) setDiscard(true);
    else close();
  };
  useOverlayBack(popup, () => {
    if (open && dismissible && !dirty && props.onBack) props.onBack();
    else leave();
  });
  if (!host?.container) return null;
  return <Drawer
    open={open}
    showSwipeHandle
    onOpenChange={(next, details) => {
      if (next) return;
      if (!dismissible) { details.cancel(); return; }
      if (dirty) { details.cancel(); setDiscard(true); }
      else close();
    }}
    onOpenChangeComplete={next => {
      if (!next && !suspended && opened.current) {
        opened.current = false;
        onClosed?.();
      }
    }}
  >
    <DrawerPrimitive.VirtualKeyboardProvider>
      <DrawerContent
        ref={popup}
        keepMounted={retain}
        container={host.container}
        className={className ? `mobile-sheet mobile-control-drawer ${className}` : "mobile-sheet mobile-control-drawer"}
        data-mobile-overlay={open ? "true" : undefined}
        data-mobile-dirty={open && dirty || undefined}
        data-full-height={fullHeight || undefined}
        initialFocus={popup}
      >
        <header className="mobile-drawer-header">
          <div>
            <DrawerTitle>{title}</DrawerTitle>
            {description && <DrawerDescription>{description}</DrawerDescription>}
          </div>
          <div className="mobile-drawer-actions">
          {headerActions}
          <HeaderIconButton icon={X} label="关闭" disabled={!dismissible} onClick={leave} />
          </div>
        </header>
        <div className="mobile-sheet-body mobile-drawer-scroll" key={title}>
          <OverlayActive.Provider value={open}>{children}</OverlayActive.Provider>
        </div>
        {discard && <WatchConfirm
          title="放弃本次修改？"
          description="本次更改尚未保存，放弃后将丢失。"
          actionLabel="放弃修改"
          cancelLabel="继续编辑"
          destructive
          onClose={() => setDiscard(false)}
          onAccept={() => { setDiscard(false); close(); }}
        />}
      </DrawerContent>
    </DrawerPrimitive.VirtualKeyboardProvider>
  </Drawer>;
}

export function WatchConfirm({
  title, description, actionLabel, cancelLabel = "取消", destructive = false, onAccept, onClose,
}: {
  title: string; description: string; actionLabel: string; cancelLabel?: string;
  destructive?: boolean; onAccept(): void; onClose(): void;
}) {
  const [open, setOpen] = useState(true);
  const accepted = useRef(false);
  const popup = useRef<HTMLDivElement>(null);
  const host = useWatchOverlays();
  useOverlayBack(popup, () => setOpen(false));
  return <AlertDialog open={open} onOpenChange={setOpen}
    onOpenChangeComplete={next => { if (!next) { if (accepted.current) onAccept(); else onClose(); } }}>
    <AlertDialogContent container={host?.container} ref={popup} className="mobile-confirm" size="sm" data-mobile-overlay="true">
      <AlertDialogHeader>
        <AlertDialogTitle>{title}</AlertDialogTitle>
        <AlertDialogDescription>{description}</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>{cancelLabel}</AlertDialogCancel>
        <AlertDialogAction variant={destructive ? "destructive" : "default"}
          onClick={() => { accepted.current = true; setOpen(false); }}>{actionLabel}</AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>;
}

// Shared aliases preserve existing Watch imports while More opts into the same controls.
export { WatchOverlaysProvider as MobileOverlaysProvider, WatchConfirm as MobileConfirm };
