package os.blazen.jessica.voice

import android.content.Context
import java.io.File

/** The wake-word models: packaged as assets, copied to files because ONNX Runtime needs paths. */
object WakeModels {

    private val FILES = listOf("melspectrogram.onnx", "embedding_model.onnx", "jessica.onnx")

    fun packaged(context: Context): Boolean =
        context.assets.list("wake").orEmpty().toList().containsAll(FILES)

    /** Copy the models on first start and after an app update. Null when they are not packaged. */
    fun install(context: Context): File? {
        if (!packaged(context)) return null
        val dir = File(context.filesDir, "wake").apply { mkdirs() }
        val stamp = File(dir, "installed")
        val version = context.packageManager.getPackageInfo(context.packageName, 0).lastUpdateTime.toString()
        if (stamp.exists() && stamp.readText() == version) return dir
        for (name in FILES) {
            context.assets.open("wake/$name").use { from -> File(dir, name).outputStream().use(from::copyTo) }
        }
        stamp.writeText(version)
        return dir
    }
}
