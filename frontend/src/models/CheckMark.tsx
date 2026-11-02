// A check's verdict beside its value: ✓ or ✕, and the word ("Cumple", "No
// cumple") for a screen reader. The verdict is always the API's; this only
// shows it, in the success or error colour and never by colour alone.
import { useTranslation } from "react-i18next";

import classes from "./models.module.css";

export function CheckMark({ passed }: { passed: boolean }) {
  const { t } = useTranslation();
  return (
    <span
      className={classes.mark}
      data-passed={passed}
      role="img"
      aria-label={t(passed ? "models.bayes.check.passed" : "models.bayes.check.failed")}
    >
      {passed ? "✓" : "✕"}
    </span>
  );
}
