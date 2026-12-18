// Шапка статьи как ее пишет публикатор Echo AI (repo_format._yaml_str, решение 895): значения в двойных кавычках
// с \\ \" \n \t снимаются как в YAML, неизвестная последовательность и голая кавычка внутри - ошибка сборки.
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseFrontMatter } from '../lib/blog.mjs';

const fm = (line) => parseFrontMatter(`---\n${line}\n---\nТекст\n`, 'a.md').meta;

test('двойные кавычки: экранирование снимается как в YAML', () => {
  assert.equal(fm('title: "Он сказал \\"да\\" \\\\ ok"').title, 'Он сказал "да" \\ ok');
  assert.equal(fm('title: "a\\nb\\tc\\/d"').title, 'a\nb\tc/d');
  assert.equal(fm('title: "просто текст"').title, 'просто текст');
  assert.equal(fm('title: ""').title, '');
});

test('одинарные кавычки: удвоенная кавычка становится одной; без кавычек значение как есть', () => {
  assert.equal(fm("title: 'It''s new'").title, "It's new");
  assert.equal(fm('title: просто \\n текст').title, 'просто \\n текст');
});

test('неизвестная последовательность и голая кавычка внутри двойных кавычек - ошибка', () => {
  assert.throws(() => fm('title: "a\\xb"'), /неизвестная последовательность/);
  assert.throws(() => fm('title: "a\\"'), /неизвестная последовательность/);
  assert.throws(() => fm('title: "a"b"'), /кавычка внутри/);
});
