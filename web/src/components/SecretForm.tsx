// components/SecretForm.tsx
//
// The install-secret form shown while the stream is refused, moved out of App.tsx unchanged (the 400-line cap).

import type { Setter } from "../appShared";

export function SecretForm({
  secret,
  setSecret,
  applySecret,
}: {
  secret: string;
  setSecret: Setter<string>;
  applySecret: (value: string) => void;
}) {
  return (
    <form
      className="secret-form"
      onSubmit={(event) => {
        event.preventDefault();
        applySecret(secret);
      }}
    >
      <p className="secret-form__lead">This page is not signed in. Enter the install secret to connect.</p>
      <label>
        install secret{" "}
        <input
          type="password"
          value={secret}
          onChange={(event) => setSecret(event.target.value)}
          aria-label="install secret"
          autoComplete="off"
        />
      </label>
      <button type="submit" className="btn primary">
        Apply
      </button>
    </form>
  );
}
