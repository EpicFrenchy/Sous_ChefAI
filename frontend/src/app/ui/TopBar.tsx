import { Link } from "react-router-dom";
import { APP_NAME } from "../config";
import { Icon } from "./Icon";

/** Settings and profile on the left, the app name centred. */
export function TopBar({ left }: { left?: React.ReactNode }) {
  return (
    <header className="topbar">
      <a href="#main" className="skip-link">Skip to content</a>
      <nav className="row" aria-label="Account">
        {left ?? (
          <>
            <Link to="/settings" className="btn ghost icon-btn" aria-label="Settings" title="Settings"><Icon name="settings" /></Link>
            <Link to="/profile" className="btn ghost icon-btn" aria-label="Profile" title="Profile"><Icon name="user" /></Link>
          </>
        )}
      </nav>
      <Link to="/" className="brand">{APP_NAME}</Link>
      <span aria-hidden="true" />
    </header>
  );
}
