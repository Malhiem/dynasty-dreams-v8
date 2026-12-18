import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";

/** What to tell a commissioner before a league change goes live. */
export const LEAGUE_CHANGE_WARNING =
  "Everyone in the league sees this change straight away, and standings, seeds and awards are worked out under the new setting. " +
  "The previous setting is kept for 30 days so support can undo the change if you ask.";

export default function ConfirmLeagueChange({ open, title, detail, onConfirm, onCancel }: {
  open: boolean; title: string; detail?: string; onConfirm: () => void; onCancel: () => void;
}) {
  return (
    <AlertDialog open={open} onOpenChange={(o) => { if (!o) onCancel(); }}>
      <AlertDialogContent data-testid="confirm-league-change">
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{detail ? `${detail} ` : ""}{LEAGUE_CHANGE_WARNING}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel data-testid="confirm-league-change-cancel">Cancel</AlertDialogCancel>
          <AlertDialogAction onClick={onConfirm} data-testid="confirm-league-change-ok">Apply change</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
