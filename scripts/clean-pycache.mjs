#!/usr/bin/env node
// prepack 钩子：清理 skeleton/ 下的 __pycache__，避免 Python 字节码误入 npm tarball。
// 背景：package.json 的 files 字段（allowlist）存在时，.npmignore 的 __pycache__ 规则
// 不总是生效；任何人本地跑一次 hook 即生成 __pycache__，prepack 确保发布前磁盘干净。
import { readdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';

function clean(dir) {
  let entries;
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return; // 目录不存在或无权限，跳过
  }
  for (const e of entries) {
    const p = join(dir, e.name);
    if (e.name === '__pycache__') {
      rmSync(p, { recursive: true, force: true });
    } else if (e.isDirectory() && e.name !== 'node_modules' && e.name !== 'vendor') {
      clean(p);
    }
  }
}

clean('skeleton');
