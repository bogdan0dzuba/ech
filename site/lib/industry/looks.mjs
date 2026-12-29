// Вид страниц отраслей: у каждой свой файл. Название обязано совпасть с пунктом INDUSTRIES (сверяет сборка и тест).
import auto from './auto.mjs';
import beauty from './beauty.mjs';
import build from './build.mjs';
import dent from './dent.mjs';
import edu from './edu.mjs';
import equip from './equip.mjs';
import estate from './estate.mjs';
import factory from './factory.mjs';
import fit from './fit.mjs';
import food from './food.mjs';
import hotel from './hotel.mjs';
import inzh from './inzh.mjs';
import it from './it.mjs';
import law from './law.mjs';
import logist from './logist.mjs';
import mebel from './mebel.mjs';
import med from './med.mjs';
import okna from './okna.mjs';
import opt from './opt.mjs';
import promserv from './promserv.mjs';
import shop from './shop.mjs';

export const LOOKS = new Map([
  auto, beauty, build, dent, edu, equip, estate, factory, fit, food, hotel, inzh, it, law, logist, mebel, med, okna, opt, promserv, shop,
].map((look) => [look.name, look]));
