package os.blazen.jessica.voice

import android.util.Log
import os.blazen.jessica.core.JessicaCoreNative

/** [WakeEngine] implemented by the Rust crate `jessica-wake`. */
class NativeWakeEngine private constructor(private val handle: Long) : WakeEngine {

    override fun push(pcm: ShortArray, n: Int): Float = JessicaCoreNative.nativeWakePush(handle, pcm, n)

    override fun lastScore(): Float = JessicaCoreNative.nativeWakeLastScore(handle)

    override fun close() = JessicaCoreNative.nativeWakeFree(handle)

    companion object {
        private const val REFRACTORY_MS = 2_500

        /** Null when the library or the models cannot be loaded; the reason is logged. */
        fun open(modelDir: String, ortLibPath: String, threshold: Float): WakeEngine? {
            if (!JessicaCoreNative.LIB_AVAILABLE) {
                Log.w(TAG, "libjessica_ffi.so is not packaged")
                return null
            }
            return try {
                val handle = JessicaCoreNative.nativeWakeNew(modelDir, ortLibPath, threshold, REFRACTORY_MS)
                if (handle != 0L) return NativeWakeEngine(handle)
                Log.e(TAG, "wake engine failed: ${JessicaCoreNative.nativeWakeLastError()}")
                null
            } catch (e: UnsatisfiedLinkError) {
                Log.e(TAG, "libjessica_ffi.so has no wake engine: ${e.message}")
                null
            }
        }

        private const val TAG = "JessicaWake"
    }
}
