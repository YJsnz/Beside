import { picker, fileIo } from '@kit.CoreFileKit';
import { common } from '@kit.AbilityKit';

const MAX_PRIVATE_PACK_BYTES: number = 16 * 1024 * 1024;

export async function selectPrivatePack(context: common.UIAbilityContext): Promise<ArrayBuffer | null> {
  const view = new picker.DocumentViewPicker(context);
  const options: picker.DocumentSelectOptions = { maxSelectNumber: 1, fileSuffixFilters: ['StoryPack ZIP|.zip'] };
  const files = await view.select(options);
  if (files.length === 0) { return null; }
  const file = await fileIo.open(files[0], fileIo.OpenMode.READ_ONLY);
  try {
    const size = (await fileIo.stat(file.fd)).size;
    if (size < 1 || size > MAX_PRIVATE_PACK_BYTES) { throw new Error('文件大小须在 16 MB 以内'); }
    const data = new ArrayBuffer(size);
    let offset = 0;
    while (offset < size) {
      const chunk = new ArrayBuffer(Math.min(65536, size - offset));
      const count = await fileIo.read(file.fd, chunk);
      if (count <= 0) { throw new Error('文件读取失败'); }
      new Uint8Array(data, offset, count).set(new Uint8Array(chunk, 0, count));
      offset += count;
    }
    return data;
  } finally { await fileIo.close(file); }
}
