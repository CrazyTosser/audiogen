const file = 'vue-3.5.13.global.prod.js'
const integrity = 'sha384-W/1Fp/LgAYO/oTn9Gs+PbeWuMuq1eQCnUMPCeg8POmMYchhzxctjEqtbiCIxDOON'

function load(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = src
    script.crossOrigin = 'anonymous'
    script.integrity = integrity
    script.onload = () => resolve(window.Vue)
    script.onerror = reject
    document.head.append(script)
  })
}

const Vue = await load('https://cdn.jsdelivr.net/npm/vue@3.5.13/dist/vue.global.prod.js')
  .catch(() => load(new URL(file, import.meta.url)))
  .catch((error) => {
    document.getElementById('startup').textContent = 'Не удалось загрузить Vue. Обновите страницу.'
    throw error
  })
export const { createApp, reactive, computed, nextTick, onMounted, onUnmounted, ref, watch, toRefs } =
  Vue
