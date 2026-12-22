import { describe, expect, it } from "vitest";
import { ApiRequestError } from "../api/types";
import { emailErrorText } from "../errors";
import { briefPublicErrorText } from "./BriefPublic";
import { deletionAdminErrorText } from "./deletion";
import { ledgerErrorText } from "./ledgerModel";
import { REAUTH_TEXT } from "./totpModel";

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

  it("смена способа входа: админу с приложением подсказка про код", () => {
    expect(emailErrorText(e)).toContain("подтвердите вход кодом в «Защите входа»");
  });
});
