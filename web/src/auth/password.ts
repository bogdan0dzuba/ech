/** Правило пароля как на сервере: от 8 до 128 символов и не совпадает с адресом почты. Сервер проверяет заново (422 weak_password). */
export const PASSWORD_MIN = 8;
export const PASSWORD_MAX = 128;
export const PASSWORD_HINT = "От 8 символов";

export function isWeakPassword(password: string, email?: string | null): boolean {
  if (password.length < PASSWORD_MIN || password.length > PASSWORD_MAX) return true;
  return !!email && password.trim().toLowerCase() === email.trim().toLowerCase();
}
