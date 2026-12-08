import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto'
import { createReadStream, createWriteStream } from 'node:fs'
import { open, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { pipeline } from 'node:stream/promises'

const [, , mode, input, output, keyPath] = process.argv
if (!['encrypt', 'decrypt'].includes(mode) || !input || !output || !keyPath) {
  throw new Error('Usage: huixin-windows-transport.mjs encrypt|decrypt INPUT OUTPUT KEY_FILE')
}

const algorithm = 'aes-256-gcm'
const nonceSize = 12
const tagSize = 16
const temporary = output + '.partial'

try {
  if (mode === 'encrypt') {
    const key = randomBytes(32)
    const nonce = randomBytes(nonceSize)
    const cipher = createCipheriv(algorithm, key, nonce)
    await writeFile(keyPath, key.toString('hex'), { flag: 'wx', mode: 0o600 })
    await writeFile(temporary, nonce, { flag: 'wx', mode: 0o600 })
    await pipeline(createReadStream(input), cipher, createWriteStream(temporary, { flags: 'a' }))
    await writeFile(temporary, cipher.getAuthTag(), { flag: 'a' })
  } else {
    const key = (await readFile(keyPath, 'utf8')).trim()
    if (!/^[a-f0-9]{64}$/.test(key)) throw new Error('Invalid signing transport key')
    const encrypted = await open(input)
    let end
    let decipher
    try {
      const { size } = await encrypted.stat()
      if (size <= nonceSize + tagSize) throw new Error('Incomplete encrypted installer')
      const nonce = Buffer.alloc(nonceSize)
      const tag = Buffer.alloc(tagSize)
      end = size - tagSize
      const header = await encrypted.read(nonce, 0, nonce.length, 0)
      const trailer = await encrypted.read(tag, 0, tag.length, end)
      if (header.bytesRead !== nonceSize || trailer.bytesRead !== tagSize) {
        throw new Error('Incomplete signing transport envelope')
      }
      decipher = createDecipheriv(algorithm, Buffer.from(key, 'hex'), nonce)
      decipher.setAuthTag(tag)
    } finally {
      await encrypted.close()
    }
    await pipeline(createReadStream(input, { start: nonceSize, end: end - 1 }), decipher,
      createWriteStream(temporary, { flags: 'wx', mode: 0o600 }))
  }
  await rename(temporary, output)
} finally {
  await rm(temporary, { force: true })
}
