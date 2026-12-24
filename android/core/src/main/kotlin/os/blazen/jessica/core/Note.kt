package os.blazen.jessica.core

import kotlinx.serialization.Serializable

/** A remembered note; mirrors `Note` in `domains/jessica-core/src/context.rs`. */
@Serializable
data class Note(
    val id: String,
    val text: String,
    val created: String,
    val title: String = "",
)
