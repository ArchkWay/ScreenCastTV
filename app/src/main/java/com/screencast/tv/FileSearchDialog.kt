package com.screencast.tv

import android.app.Activity
import android.app.Dialog
import android.os.Bundle
import android.view.Gravity
import android.view.KeyEvent
import android.view.LayoutInflater
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

class FileSearchDialog(
    activity: Activity,
    private val hits: List<Hit>,
    private val onPick: (Hit) -> Unit,
) : Dialog(activity, android.R.style.Theme_Black_NoTitleBar_Fullscreen) {

    data class Hit(
        val name: String,
        val meta: String,
        val haystack: String,
        val payload: Any,
    )

    private enum class Layout { RU, EN, NUM }

    private lateinit var queryText: TextView
    private lateinit var keyboard: LinearLayout
    private lateinit var results: LinearLayout
    private lateinit var empty: TextView
    private lateinit var scroll: ScrollView
    private var query = ""
    private var layout = Layout.RU
    private var firstKey: View? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.dialog_file_search)
        queryText = findViewById(R.id.searchQuery)
        keyboard = findViewById(R.id.searchKeyboard)
        results = findViewById(R.id.searchResults)
        empty = findViewById(R.id.searchEmpty)
        scroll = findViewById(R.id.searchScroll)
        setCancelable(true)
        drawQuery()
        drawKeyboard()
        showHits(hits.take(LIMIT))
        firstKey?.post { firstKey?.requestFocus() }
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode == KeyEvent.KEYCODE_DEL) {
            backspace()
            return true
        }
        val ch = event.unicodeChar.toChar()
        if (!ch.isISOControl() && ch != '\u0000') {
            append(ch.lowercaseChar().toString())
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    private fun append(chunk: String) {
        query += chunk
        refresh()
    }

    private fun backspace() {
        if (query.isEmpty()) return
        query = query.dropLast(1)
        refresh()
    }

    private fun clearQuery() {
        query = ""
        refresh()
    }

    private fun refresh() {
        drawQuery()
        val needle = normalize(query)
        val shown = if (needle.isEmpty()) {
            hits.take(LIMIT)
        } else {
            hits.filter { normalize(it.haystack).contains(needle) }.take(LIMIT)
        }
        showHits(shown)
    }

    private fun drawQuery() {
        queryText.text = if (query.isEmpty()) {
            context.getString(R.string.search_query_empty)
        } else {
            query
        }
    }

    private fun showHits(shown: List<Hit>) {
        results.removeAllViews()
        if (shown.isEmpty()) {
            empty.visibility = View.VISIBLE
            empty.setText(
                if (query.isBlank()) R.string.search_hint else R.string.search_empty,
            )
            return
        }
        empty.visibility = View.GONE
        val inflater = LayoutInflater.from(context)
        shown.forEach { hit ->
            val row = inflater.inflate(R.layout.item_pc_file, results, false)
            row.findViewById<TextView>(R.id.fileName).text = hit.name
            row.findViewById<TextView>(R.id.fileMeta).text = hit.meta
            row.setOnClickListener {
                dismiss()
                onPick(hit)
            }
            results.addView(row)
        }
        scroll.scrollTo(0, 0)
    }

    private fun drawKeyboard() {
        keyboard.removeAllViews()
        firstKey = null
        rowsFor(layout).forEach { rowKeys ->
            val row = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { topMargin = dp(6) }
            }
            rowKeys.forEach { key ->
                row.addView(makeKey(key))
            }
            keyboard.addView(row)
        }
    }

    private fun makeKey(key: Key): Button {
        val button = Button(context).apply {
            text = key.label
            isAllCaps = false
            textSize = if (key.label.length > 2) 15f else 18f
            setTextColor(0xFFFFFFFF.toInt())
            setBackgroundResource(R.drawable.tv_button)
            isFocusable = true
            isFocusableInTouchMode = true
            setPadding(dp(8), dp(8), dp(8), dp(8))
            setOnClickListener { onKey(key) }
        }
        val lp = LinearLayout.LayoutParams(0, dp(48), key.weight).apply {
            marginStart = dp(4)
            marginEnd = dp(4)
        }
        button.layoutParams = lp
        if (firstKey == null) firstKey = button
        return button
    }

    private fun onKey(key: Key) {
        when (key.action) {
            Action.CHAR -> append(key.value)
            Action.SPACE -> append(" ")
            Action.BACK -> backspace()
            Action.CLEAR -> clearQuery()
            Action.RU -> {
                layout = Layout.RU
                drawKeyboard()
            }
            Action.EN -> {
                layout = Layout.EN
                drawKeyboard()
            }
            Action.NUM -> {
                layout = Layout.NUM
                drawKeyboard()
            }
        }
    }

    private fun rowsFor(kind: Layout): List<List<Key>> {
        return when (kind) {
            Layout.RU -> listOf(
                chars("йцукенгшщзх"),
                chars("фывапролджэ"),
                chars("ячсмитьбю"),
                listOf(
                    Key("EN", Action.EN, 1.1f),
                    Key("123", Action.NUM, 1.1f),
                    Key(context.getString(R.string.search_space), Action.SPACE, 2.2f),
                    Key("⌫", Action.BACK, 1.1f),
                    Key(context.getString(R.string.search_clear), Action.CLEAR, 1.3f),
                ),
            )
            Layout.EN -> listOf(
                chars("qwertyuiop"),
                chars("asdfghjkl"),
                chars("zxcvbnm"),
                listOf(
                    Key("РУ", Action.RU, 1.1f),
                    Key("123", Action.NUM, 1.1f),
                    Key(context.getString(R.string.search_space), Action.SPACE, 2.2f),
                    Key("⌫", Action.BACK, 1.1f),
                    Key(context.getString(R.string.search_clear), Action.CLEAR, 1.3f),
                ),
            )
            Layout.NUM -> listOf(
                chars("1234567890"),
                chars("-_.'()[]"),
                listOf(
                    Key("РУ", Action.RU, 1.1f),
                    Key("EN", Action.EN, 1.1f),
                    Key(context.getString(R.string.search_space), Action.SPACE, 2.2f),
                    Key("⌫", Action.BACK, 1.1f),
                    Key(context.getString(R.string.search_clear), Action.CLEAR, 1.3f),
                ),
            )
        }
    }

    private fun chars(text: String): List<Key> = text.map { Key(it.toString(), Action.CHAR, 1f, it.toString()) }

    private fun dp(value: Int): Int = (value * context.resources.displayMetrics.density).toInt()

    private enum class Action { CHAR, SPACE, BACK, CLEAR, RU, EN, NUM }

    private class Key(
        val label: String,
        val action: Action,
        val weight: Float,
        val value: String = "",
    )

    companion object {
        private const val LIMIT = 80

        fun normalize(text: String): String {
            return text.trim().lowercase().replace('ё', 'е').replace(" ", "")
        }
    }
}
