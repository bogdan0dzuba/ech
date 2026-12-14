import { describe, expect, it } from "vitest";
import { ApiRequestError } from "../api/types";
import { briefPublicErrorText } from "./BriefPublic";
import { deletionAdminErrorText } from "./deletion";
import { ledgerErrorText } from "./ledger";
import { REAUTH_TEXT } from "./totp";

// 403 reauth_required во всех экранах админки ведет к вводу кода (ActionError показывает поле по REAUTH_TEXT), а не к «войдите заново».
describe("тексты reauth_required", () => {
  const e = new ApiRequestError("reauth_required", 403);
  it.each([
    ["облачный бриф", briefPublicErrorText],
    ["заявки на удаление", deletionAdminErrorText],
    ["финансы", ledgerErrorText],
  ])("%s", (_name, fn) => {
    expect(fn(e)).toBe(REAUTH_TEXT);
  });
});
