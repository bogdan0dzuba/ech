/** Правило пароля как на сервере (passwords.weak): от 8 до 128 символов (считаются символы, не UTF-16), не из одних
 * пробелов, не совпадает с адресом почты и его частью до @. Сервер проверяет заново (422 weak_password). */
export const PASSWORD_MIN = 8;
export const PASSWORD_MAX = 128;
export const PASSWORD_HINT = "От 8 символов";

export function isWeakPassword(password: string, email?: string | null): boolean {
  const len = [...password].length;
  if (len < PASSWORD_MIN || len > PASSWORD_MAX || password.trim() === "") return true;
  if (!email) return false;
  const low = password.trim().toLowerCase();
  const addr = email.trim().toLowerCase();
  return low === addr || low === addr.split("@")[0];
}
