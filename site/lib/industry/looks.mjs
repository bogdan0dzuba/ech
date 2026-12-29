// Вид страниц отраслей: у каждой свой файл. Название обязано совпасть с пунктом INDUSTRIES (сверяет сборка и тест).
import build from './build.mjs';
import equip from './equip.mjs';
import estate from './estate.mjs';
import factory from './factory.mjs';
import it from './it.mjs';
import logist from './logist.mjs';
import mebel from './mebel.mjs';
import med from './med.mjs';
import okna from './okna.mjs';
import opt from './opt.mjs';
import promserv from './promserv.mjs';

export const LOOKS = new Map([
  build, equip, estate, factory, it, logist, mebel, med, okna, opt, promserv,
].map((look) => [look.name, look]));
